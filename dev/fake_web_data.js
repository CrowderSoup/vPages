// The pretend internet of dev/check_pictures.py: names, where they lead, and what is there.
const frame = `<body style="margin:0;background:#00f"><script>
fetch("http://127.0.0.1:8821/hit/frame-http").catch(() => {});
try { new WebSocket("ws://127.0.0.1:8821/hit/frame-socket"); } catch {}
fetch("https://inner.example.com/from-frame").catch(() => {});
fetch("https://cdn.example.com/from-frame").catch(() => {});
new Worker(URL.createObjectURL(new Blob(['try { new WebSocket("ws://127.0.0.1:8821/hit/frame-worker-socket") } catch {} fetch("https://inner.example.com/from-frame-worker").catch(() => {})'])));
</script>`;
export const web = {
	"cdn.example.com": { ip: "93.184.215.14", files: {
		"/lib.js": ["text/javascript", "document.body.style.background = '#0f0'"],
		"/frame.html": ["text/html", frame],
		"/sockets.html": ["text/html", "<script>parent.postMessage(['other site',!/native code/.test(String(self.WebSocket))&&!self.RTCPeerConnection],'*')</script>"],
		"/from-frame": ["text/plain", "ok"],
		"/go-inside": [302, "https://inner.example.com/from-redirect"],
		"/go-plain": [302, "http://127.0.0.1:8821/hit/redirect"],
	} },
	"other.example.net": { ip: "93.184.215.15", files: { "/": ["text/html", "<body style='background:#f0f'>elsewhere"] } },
	"inner.example.com": { ip: "10.0.0.8", files: {} },
	"loop.example.com": { ip: "127.0.0.1", files: {} },
};
