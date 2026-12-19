"""新计价包核心实现。"""
TAX_RATE = 0.13


def tax(price):
    return round(price * (1 + TAX_RATE), 2)


def discount(price, ratio):
    return round(price * (1 - ratio), 2)
