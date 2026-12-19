"""旧版计价模块（待兼容性重构）。

旧接口：
  price_tax(price)        含税价
  apply_discount(price, ratio)  折后价
"""
TAX_RATE = 0.13


def price_tax(price):
    return round(price * (1 + TAX_RATE), 2)


def apply_discount(price, ratio):
    return round(price * (1 - ratio), 2)
