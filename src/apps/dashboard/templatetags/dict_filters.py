from django import template

register = template.Library()


@register.filter
def get_item(obj, key):
    """返回 dict 中的值，相当于 obj[key]"""
    if obj is None:
        return None
    return obj.get(key)
