from abc import ABC, abstractmethod
from typing import Any
from collections.abc import Coroutine

type Coro[T] = Coroutine[Any, Any, T]


class Info(ABC):

    @property
    @abstractmethod
    def info(self) -> dict[str, Any]:
        """信息"""
        raise NotImplementedError

    def __repr__(self) -> str:
        return repr({self.__class__.__name__: self.info})
