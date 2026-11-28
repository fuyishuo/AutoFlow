"""recognize 包：判定与条件求值。"""

from .checks import ColorCheck, Result, SamplePoint, TemplateCheck
from .evaluator import Evaluator

__all__ = ["ColorCheck", "TemplateCheck", "SamplePoint", "Result", "Evaluator"]
