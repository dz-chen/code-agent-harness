"""EventLog 模块异常层次."""


class EventLogError(Exception):
    """事件存储与一致性错误基类."""


class InvalidEventError(EventLogError):
    """validate_event 拒绝候选事件."""


class InvalidForkSourceError(EventLogError):
    """fork source 不是完整 turn 边界."""


class ConcurrentAppendError(EventLogError):
    """stale head 乐观并发校验失败."""


class ReplayError(EventLogError):
    """replay 遇破坏树结构或非法历史."""


class UnknownEventTypeError(EventLogError):
    """append 遇未知事件类型."""


class InvalidBranchIdError(EventLogError):
    """branch_id 非法或冲突."""


class UnsupportedSchemaVersionError(EventLogError):
    """数据库 user_version 高于支持版本."""


class UnsupportedEventSchemaError(EventLogError):
    """replay 遇不支持的事件 schema_version."""


class InvalidDatabaseError(EventLogError):
    """数据库 schema 校验失败."""


class ExportError(EventLogError):
    """JSONL 导出失败."""
