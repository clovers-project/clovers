"""clovers 0.5"""

__version__ = "0.5"
__description__ = "高度自定义的聊天平台 Python 异步机器人指令-响应插件框架"


from .plugin import Handle, TempHandle, Plugin
from .base import Result, Event, Adapter, EventType
from .core import AdapterCore, PluginLoader, CloversCore, CloversMultiCore

__all__ = [
    "Handle",
    "TempHandle",
    "Plugin",
    "Result",
    "Event",
    "Adapter",
    "EventType",
    "AdapterCore",
    "PluginLoader",
    "CloversCore",
    "CloversMultiCore",
]
