from calc_lib import price_tax, apply_discount


def order_total(price, discount_ratio):
    """先计税再打折，返回折后总价。"""
    return apply_discount(price_tax(price), discount_ratio)
