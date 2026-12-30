"""事件与运行时对象模型的集中导出; 类型唯一定义处为 harness.protocol.  
- 叫model取的是: domain model / data model 的含义  
- 本质上此文件没有必要存在,使用的地方直接 import harness.protocol即可.  
    => 只是design.md 中3.1显式写了model.py,才生成此文件.当时没有review到位...
"""

from harness.protocol import (
    SCHEMA_VERSION,
    BranchRef,
    ErrorInfo,
    Event,
    EventDraft,
    EventType,
    Message,
    State,
)

__all__ = [
    "BranchRef",
    "ErrorInfo",
    "Event",
    "EventDraft",
    "EventType",
    "Message",
    "SCHEMA_VERSION",
    "State",
]
