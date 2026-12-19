"""旧版计价模块（向后兼容包装，实际逻辑已迁到 pricing 包）。"""
from pricing import tax, discount

# 旧接口名保留，供存量调用方继续使用。
price_tax = tax
apply_discount = discount
