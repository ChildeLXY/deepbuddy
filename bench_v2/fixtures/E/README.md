# E 多文件兼容性重构

旧版计价库 `calc_lib.py`，`orders.py` 仍在调用旧接口。

重构要求：
1. 把计价逻辑拆到新的 `pricing` 包，提供 `tax(price)` 与 `discount(price, ratio)` 两个函数；
2. `calc_lib.py` 保留向后兼容的旧接口（`price_tax`、`apply_discount`），行为数值不变；
3. `orders.py` 不需要改动，旧调用路径必须继续工作；
4. 新旧调用都要通过冒烟校验。
