from django import template

register = template.Library()


@register.filter
def filesize(value):
    try:
        size = int(value)
    except (TypeError, ValueError):
        return value
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        text = f"{size / 1024:.1f}".rstrip("0").rstrip(".")
        return f"{text} KB"
    text = f"{size / 1024 / 1024:.1f}".rstrip("0").rstrip(".")
    return f"{text} MB"


@register.filter
def num(value):
    """1234 -> 1,234."""
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return value


@register.simple_tag
def delta(change, current=0):
    """Up or down on the period before, as a coloured arrow and a percent."""
    from django.utils.html import format_html

    if change is None:
        return format_html('<span class="delta flat">{}</span>', "new" if current else "–")
    pct = round(change * 100)
    if abs(pct) < 1:
        return format_html('<span class="delta flat">{}</span>', "±0%")
    arrow, cls = ("↑", "up") if pct > 0 else ("↓", "down")
    return format_html('<span class="delta {}">{} {}%</span>', cls, arrow, f"{abs(pct):,}")


@register.filter
def pct_of(value, total):
    """A share as a short percent: 21%, 0.4%."""
    try:
        share = int(value) / int(total) * 100
    except (TypeError, ValueError, ZeroDivisionError):
        return "0%"
    return f"{share:.1f}%" if share < 0.95 else f"{share:.0f}%"
