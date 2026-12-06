"""clovers 0.5"""

__version__ = "0.5"
__description__ = "高度自定义的聊天平台 Python 异步机器人指令-响应插件框架"

from .adapter import Result, Event, EventType, Adapter
from .plugin import Handle, TempHandle, Plugin
from .core import AdapterCore, PluginLoader, CloversCore, CloversMultiCore

__all__ = [
    "Result",
    "Event",
    "EventType",
    "Adapter",
    "Handle",
    "TempHandle",
    "Plugin",
    "AdapterCore",
    "PluginLoader",
    "CloversCore",
    "CloversMultiCore",
]
