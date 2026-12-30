"""submit 完成信号工具."""

from __future__ import annotations

from harness.protocol import JSONDict, ToolResult, ToolSchema


class SubmitTool:
    """提交最终答案, 不产生外部副作用."""

    name = "submit"
    """工具名."""
    schema: ToolSchema = {
        "name": "submit",
        "type": "object",
        "required": ["answer"],
        "properties": {"answer": {"type": "string"}},
        "description": "Submit the final answer and finish the task.",
    }
    """参数 JSON Schema 与工具说明."""

    def __init__(self) -> None:
        pass

    def execute(self, arguments: JSONDict) -> ToolResult:
        """把 answer 作为 output 返回, 允许空字符串."""
        answer = arguments.get("answer")
        if not isinstance(answer, str):
            return ToolResult(
                ok=False,
                output="",
                error="answer must be string",
                error_code="invalid_arguments",
                stderr="",
                exit_code=None,
                timed_out=False,
                signal=None,
                truncated=False,
                duration=0.0,
                bytes_count=0,
            )
        return ToolResult(
            ok=True,
            output=answer,
            error=None,
            error_code=None,
            stderr="",
            exit_code=None,
            timed_out=False,
            signal=None,
            truncated=False,
            duration=0.0,
            bytes_count=0,
        )
