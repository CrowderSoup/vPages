"""A small OpenID Connect server for checks. It signs in whoever is next, and gets things wrong when it is told to."""
import base64, hashlib, json, secrets, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
number = lambda n: b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


class Provider:
    def __init__(self, port, client="vpages", secret="dev-secret"):
        self.port, self.issuer, self.client, self.secret = port, f"http://localhost:{port}", client, secret
        self.key, self.other = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))
        self.codes, self.tokens, self.asked = {}, {}, []
        # It takes email too, and answers with this status.
        self.letters, self.mail_status = [], 200
        # Asked for by a page while its picture was taken, which should never happen.
        self.hits = []
        self.person = {"sub": "sub-ada", "preferred_username": "ada", "name": "Ada Lovelace", "email": "ada@example.com", "email_verified": True}
        # What to get wrong: claims to change in the ID token, its header, which key signs, what /userinfo says.
        self.wrong = {}
        me = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self): me.hits.append(self.path) if self.path.startswith("/hit") else None; me.get(self)
            def do_POST(self): me.post(self)
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self): self.server.shutdown()

    def answer(self, h, status, data, **headers):
        body = json.dumps(data).encode()
        h.send_response(status)
        for k, v in {"content-type": "application/json", "content-length": str(len(body)), **headers}.items(): h.send_header(k, v)
        h.end_headers(); h.wfile.write(body)

    def token(self, nonce):
        head = {"alg": "RS256", "typ": "JWT", "kid": "one", **self.wrong.get("head", {})}
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": self.client, "sub": self.person["sub"], "iat": now, "exp": now + 600, "nonce": nonce, **self.wrong.get("claims", {})}
        body = b64(json.dumps(head).encode()) + "." + b64(json.dumps({k: v for k, v in claims.items() if v is not None}).encode())
        key = self.other if self.wrong.get("key") else self.key
        sig = "" if head["alg"] == "none" else b64(key.sign(body.encode(), padding.PKCS1v15(), hashes.SHA256()))
        return f"{body}.{sig}"

    def get(self, h):
        url = urlsplit(h.path); q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/.well-known/openid-configuration":
            at = self.issuer
            return self.answer(h, 200, {"issuer": self.wrong.get("issuer", at), "authorization_endpoint": f"{at}/authorize", "token_endpoint": f"{at}/token", "userinfo_endpoint": f"{at}/userinfo", "jwks_uri": f"{at}/jwks.json"})
        if url.path == "/jwks.json":
            n = self.key.public_key().public_numbers()
            return self.answer(h, 200, {"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": "one", "n": number(n.n), "e": number(n.e)}]})
        if url.path == "/authorize":
            code = secrets.token_urlsafe(16)
            self.asked.append(q); self.codes[code] = q
            h.send_response(302); h.send_header("location", f"{q['redirect_uri']}?{urlencode({'code': code, 'state': q['state'], 'iss': self.issuer})}"); h.send_header("content-length", "0"); h.end_headers()
            return
        if url.path == "/userinfo":
            nonce = self.tokens.get((h.headers.get("authorization") or "").removeprefix("Bearer "))
            return self.answer(h, 200, {**self.person, **self.wrong.get("userinfo", {})}) if nonce else self.answer(h, 401, {})
        self.answer(h, 404, {})

    def post(self, h):
        if h.path == "/emails":
            self.letters.append((dict(h.headers), json.loads(h.rfile.read(int(h.headers["content-length"])))))
            return self.answer(h, self.mail_status, {"id": "x"})
        form = {k: v[0] for k, v in parse_qs(h.rfile.read(int(h.headers.get("content-length") or 0)).decode()).items()}
        asked = self.codes.pop(form.get("code"), None)
        good = h.path == "/token" and asked and form.get("grant_type") == "authorization_code" and form.get("client_id") == self.client and form.get("client_secret") == self.secret and form.get("redirect_uri") == asked["redirect_uri"] and asked.get("code_challenge_method") == "S256" and b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest()) == asked["code_challenge"]
        if not good: return self.answer(h, 400, {"error": "invalid_grant"})
        access = secrets.token_urlsafe(16); self.tokens[access] = asked["nonce"]
        self.answer(h, 200, {"access_token": access, "token_type": "Bearer", "expires_in": 600, "id_token": self.token(asked["nonce"])})


if __name__ == "__main__":
    p = Provider(int(sys.argv[1]) if len(sys.argv) > 1 else 8821)
    print("signing in Ada at", p.issuer)
    threading.Event().wait()
