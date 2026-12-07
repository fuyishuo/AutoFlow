"""control 包：鼠标操作与 (0, 0) 紧急保护。"""

from .mouse import FailSafeException, check_failsafe, click, long_press, swipe

__all__ = ["FailSafeException", "check_failsafe", "click", "long_press", "swipe"]
