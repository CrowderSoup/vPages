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
