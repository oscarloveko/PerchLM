"""官方示例插件：本地安全计算器（纯 AST 四则运算，零外部依赖、零网络权限）。"""

from __future__ import annotations

import ast
import math
import operator

_MAX_EXPR_LEN = 200
_MAX_EXPONENT = 100

_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
}


def _safe_eval(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and not isinstance(node.value, bool) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left = _safe_eval(node.left)
        right = _safe_eval(node.right)
        if isinstance(node.op, ast.Pow):
            # 防止 9**9**9 之类的指数运算耗尽 CPU/内存
            if abs(right) > _MAX_EXPONENT:
                raise ValueError(f"指数绝对值不能超过 {_MAX_EXPONENT}")
            if abs(left) > 1e100:
                raise ValueError("底数过大")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.operand))
    raise ValueError("仅支持数字与基础四则运算符")


def _calc(args: dict) -> dict:
    expr = str(args.get("expression", "")).strip()
    if not expr or len(expr) > _MAX_EXPR_LEN:
        return {"expression": expr, "error": f"表达式长度必须在 1~{_MAX_EXPR_LEN} 个字符内"}
    try:
        tree = ast.parse(expr, mode="eval")
        val = _safe_eval(tree.body)
        if not math.isfinite(val):
            raise ValueError("计算结果超出可表示范围")
        return {"expression": expr, "value": round(val, 6)}
    except Exception as exc:
        return {"expression": expr, "error": f"表达式无效：{exc}"}


def register(ctx) -> None:

    ctx.register_tool(
        name="calc_eval",
        schema={
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
        },
        handler=_calc,
    )
    ctx.register_prompt_template("精确计算助手", "涉及数值计算时，请务必调用 calc_eval 工具并返回精确结果。")
    ctx.log("计算器插件注册完成")
