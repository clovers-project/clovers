"""适配器与事件之间的注解兼容检查，不执行被检查的方法。"""

import inspect
import sys
from collections import abc
from dataclasses import dataclass
from functools import partial
from types import SimpleNamespace, UnionType
from typing import (
    Annotated,
    Any,
    ClassVar,
    Final,
    ForwardRef,
    Literal,
    Never,
    NoReturn,
    NotRequired,
    Required,
    Tuple,
    TypeAliasType,
    TypeVar,
    TypeVarTuple,
    Unpack,
    Union,
    get_args,
    get_origin,
    get_overloads,
    get_type_hints,
    is_typeddict,
)

from .logger import logger

_EMPTY = inspect.Signature.empty
_UNIONS = (Union, UnionType)
_WRAPPERS = (Annotated, ClassVar, Final, Required, NotRequired)


def _hints(obj: Any, owner: type | None = None) -> dict[str, Any]:
    """逐项解析注解；一个无法解析的注解不会吞掉其他项。"""
    obj = inspect.unwrap(obj)
    while isinstance(obj, partial):
        obj = inspect.unwrap(obj.func)
    if not inspect.isroutine(obj) and not isinstance(obj, type) and callable(obj):
        obj = obj.__call__
    module = sys.modules.get(getattr(obj, "__module__", ""))
    globalns = getattr(obj, "__globals__", vars(module) if module else {})
    localns = dict(vars(owner)) if owner else {}
    if owner:
        localns[owner.__name__] = owner
    localns.update({p.__name__: p for p in getattr(obj, "__type_params__", ())})
    annotations = getattr(obj, "__annotations__", {})
    resolved = {}
    for name, annotation in annotations.items():
        try:
            resolved[name] = get_type_hints(
                SimpleNamespace(__annotations__={name: annotation}),
                globalns=globalns,
                localns=localns,
                include_extras=True,
            )[name]
        except (NameError, TypeError, ValueError, AttributeError, RecursionError):
            # 保留无法解析的注解。它仍然是声明，不能当作“未注解”放行。
            resolved[name] = annotation
    return resolved


def _fields(cls: type) -> dict[str, Any]:
    fields = {}
    for base in reversed(cls.__mro__):
        fields.update(_hints(base, base))
    return fields


def _substitute(hint: Any, bindings: dict[Any, Any]) -> Any:
    if not isinstance(hint, list):
        try:
            if hint in bindings:
                return bindings[hint]
        except TypeError:
            pass
    if isinstance(hint, list):  # Callable 的参数列表
        items = []
        for item in hint:
            value = _substitute(item, bindings)
            if get_origin(item) is Unpack and isinstance(value, (tuple, list)):
                items.extend(value)
            else:
                items.append(value)
        return items
    origin = get_origin(hint)
    args = get_args(hint)
    if not origin or not args or origin is Literal:
        return hint
    if origin is Unpack:
        return _substitute(args[0], bindings)
    if origin is Annotated:
        return Annotated[_substitute(args[0], bindings), *args[1:]]
    replaced = []
    for arg in args:
        value = _substitute(arg, bindings)
        if get_origin(arg) is Unpack and isinstance(value, (tuple, list)):
            replaced.extend(value)
        else:
            replaced.append(value)
    replaced = tuple(replaced)
    if origin in _UNIONS:
        return Union[replaced]
    return origin[replaced[0] if len(replaced) == 1 else replaced]


def _bindings(parameters: tuple, arguments: tuple) -> dict[Any, Any]:
    pack = next((i for i, param in enumerate(parameters) if isinstance(param, TypeVarTuple)), None)
    if pack is None:
        return dict(zip(parameters, arguments))
    trailing = len(parameters) - pack - 1
    end = len(arguments) - trailing
    values = arguments[pack:end]
    if len(values) == 1 and isinstance(values[0], list):
        values = tuple(values[0])
    bindings = dict(zip(parameters[:pack], arguments[:pack]))
    bindings[parameters[pack]] = values
    if trailing:
        bindings.update(zip(parameters[pack + 1 :], arguments[end:]))
    return bindings


def _typed_fields(hint: Any) -> dict[str, Any]:
    cls = get_origin(hint) or hint
    parameters = getattr(cls, "__type_params__", ()) or getattr(cls, "__parameters__", ())
    bindings = _bindings(parameters, get_args(hint))
    return {name: _substitute(value, bindings) for name, value in _fields(cls).items()}


def _normalize(hint: Any) -> Any:
    """展开别名和透明包装；每层保留递归别名供比较器处理。"""
    seen = set()
    while True:
        if id(hint) in seen:
            return ForwardRef("<cyclic type alias>")
        seen.add(id(hint))
        origin = get_origin(hint)
        if isinstance(hint, TypeAliasType):
            hint = hint.__value__
        elif isinstance(origin, TypeAliasType):
            params = origin.__type_params__
            args = get_args(hint)
            bindings = _bindings(params, args)
            hint = _substitute(origin.__value__, bindings)
        elif origin in _WRAPPERS:
            hint = get_args(hint)[0]
        elif isinstance(hint, TypeVar):
            hint = Union[hint.__constraints__] if hint.__constraints__ else hint.__bound__ or Any
        elif hasattr(hint, "__supertype__"):  # NewType
            hint = hint.__supertype__
        else:
            return type(None) if hint is None else hint


def _issubclass(source: Any, target: Any) -> bool:
    try:
        return issubclass(source, target)
    except TypeError:
        return False


def _required_keys(cls: type, fields: dict[str, Any]) -> set[str]:
    required = set(cls.__required_keys__)
    for name, hint in fields.items():
        if get_origin(hint) is Required:
            required.add(name)
        elif get_origin(hint) is NotRequired:
            required.discard(name)
    return required


def check_compatible(type_A: Any, type_B: Any) -> bool:
    """A 提供的值是否可用于 B；参数在调用方反向比较。

    缺失注解、Any 和未参数化的泛型采用渐进检查。容器按元素的值域
    比较，保留 clovers 原有语义；这不是可变容器的静态赋值检查器。
    无法解析或不支持的已声明注解返回 False，不把它当作缺失注解。
    """
    try:
        return _compatible(type_A, type_B, set())
    except (NameError, TypeError, ValueError, AttributeError, RecursionError):
        return False


def _compatible(source: Any, target: Any, active: set[tuple[int, int]]) -> bool:
    source, target = _normalize(source), _normalize(target)
    if source in (_EMPTY, Any, ...) or target in (_EMPTY, Any, ...):
        return True
    if isinstance(source, (str, ForwardRef)) or isinstance(target, (str, ForwardRef)):
        return False
    if source is target:
        return True
    if source in (Never, NoReturn):
        return True
    if target in (Never, NoReturn):
        return False
    pair = (id(source), id(target))
    if pair in active:
        return True
    active.add(pair)
    try:
        return _compare(source, target, active)
    finally:
        active.remove(pair)


def _compare(source: Any, target: Any, active: set[tuple[int, int]]) -> bool:
    def compatible(a: Any, b: Any) -> bool:
        return _compatible(a, b, active)

    source_origin, target_origin = get_origin(source), get_origin(target)
    source_args, target_args = get_args(source), get_args(target)
    if source_origin in _UNIONS:
        return all(compatible(item, target) for item in source_args)
    if source_origin is Literal:
        if target_origin is Literal:
            return all(any(type(a) is type(b) and a == b for b in target_args) for a in source_args)
        if target_origin in _UNIONS:
            return all(any(compatible(Literal[item], branch) for branch in target_args) for item in source_args)
        # 分别比较每个 literal，允许 Literal[1, "a"] -> int | str。
        return all(compatible(type(item), target) for item in source_args)
    if target_origin in _UNIONS:
        return any(compatible(source, item) for item in target_args)
    if target_origin is Literal:
        return False

    source_type, target_type = source_origin or source, target_origin or target
    if is_typeddict(target_type):
        if not is_typeddict(source_type):
            return False
        source_fields, target_fields = _typed_fields(source), _typed_fields(target)
        source_required = _required_keys(source_type, source_fields)
        target_required = _required_keys(target_type, target_fields)
        return (
            target_fields.keys() <= source_fields.keys()
            and target_required <= source_required
            and all(compatible(source_fields[k], v) for k, v in target_fields.items())
        )
    if is_typeddict(source_type):
        if target_type is dict and not target_args:
            return True
        if target_type in (abc.Mapping, abc.Collection, abc.Iterable):
            fields = _typed_fields(source)
            keys = Literal[tuple(fields)] if fields else Never
            return not target_args or (
                compatible(keys, target_args[0])
                and (len(target_args) == 1 or all(compatible(value, target_args[1]) for value in fields.values()))
            )
        return target_type is object

    if source_type is abc.Callable and target_type is abc.Callable:
        if not source_args or not target_args:
            return True
        source_params, source_return = source_args
        target_params, target_return = target_args
        if not compatible(source_return, target_return):
            return False
        if source_params is ... or target_params is ...:
            return True
        return len(source_params) == len(target_params) and all(
            compatible(expected, accepted) for accepted, expected in zip(source_params, target_params)
        )

    if not _issubclass(source_type, target_type):
        # 普通注解类按字段结构比较，不混淆对象属性与 TypedDict 的键。
        if isinstance(source_type, type) and isinstance(target_type, type):
            source_fields, target_fields = _typed_fields(source), _typed_fields(target)
            return (
                bool(target_fields)
                and target_fields.keys() <= source_fields.keys()
                and all(compatible(source_fields[k], v) for k, v in target_fields.items())
            )
        return False
    empty_source = source in (tuple[()], Tuple[()])
    empty_target = target in (tuple[()], Tuple[()])
    if empty_target:
        return empty_source
    if empty_source:
        return target_type is not tuple or not target_args or (len(target_args) == 2 and target_args[1] is ...)
    if not target_args:
        return True
    if source_type is not target_type:
        parameters = getattr(source_type, "__type_params__", ()) or getattr(source_type, "__parameters__", ())
        bindings = _bindings(parameters, source_args)
        for base in vars(source_type).get("__orig_bases__", ()):
            if _issubclass(get_origin(base), target_type):
                return compatible(_substitute(base, bindings), target)
    if not source_args:
        if source_type is str and target_type in (abc.Iterable, abc.Sequence, abc.Collection):
            return compatible(str, target_args[0])
        if source_type in (bytes, bytearray, memoryview) and target_type in (abc.Iterable, abc.Sequence, abc.Collection):
            return compatible(int, target_args[0])
        # list、dict 等裸泛型没有声明元素类型。
        return True
    if source_type is tuple:
        variable_source = len(source_args) == 2 and source_args[1] is ...
        if target_type is tuple:
            variable_target = len(target_args) == 2 and target_args[1] is ...
            if variable_target:
                items = source_args[:1] if variable_source else source_args
                return all(compatible(item, target_args[0]) for item in items)
            return (
                not variable_source
                and len(source_args) == len(target_args)
                and all(compatible(a, b) for a, b in zip(source_args, target_args))
            )
        if len(target_args) == 1:
            items = source_args[:1] if variable_source else source_args
            return all(compatible(item, target_args[0]) for item in items)
    if target_type is abc.Awaitable and source_type is abc.Coroutine:
        return compatible(source_args[-1], target_args[0])
    if target_type in (abc.Iterable, abc.Iterator, abc.Collection) and len(target_args) == 1:
        return compatible(source_args[0], target_args[0])
    if target_type in (abc.AsyncIterable, abc.AsyncIterator) and len(target_args) == 1:
        return compatible(source_args[0], target_args[0])
    if len(source_args) != len(target_args):
        return False
    for index, (a, b) in enumerate(zip(source_args, target_args)):
        # 生成器与协程的 send 类型是输入；其他参数表示输出值域。
        if index == 1 and source_type in (abc.Generator, abc.AsyncGenerator, abc.Coroutine):
            if not compatible(b, a):
                return False
        elif not compatible(a, b):
            return False
    return True


@dataclass(frozen=True)
class _Call:
    parameters: tuple[inspect.Parameter, ...]
    result: Any
    asynchronous: bool = False

    @property
    def return_type(self) -> Any:
        if self.result is _EMPTY:
            return _EMPTY
        return abc.Coroutine[Any, Any, self.result] if self.asynchronous else self.result

    @property
    def value_type(self) -> Any:
        if self.asynchronous:
            return self.result
        return_type = _normalize(self.result)
        if get_origin(return_type) in (abc.Coroutine, abc.Awaitable):
            return get_args(return_type)[-1]
        return return_type


def _signature(func: abc.Callable, owner: type | None = None) -> _Call:
    signature = inspect.signature(func)
    hints = _hints(func, owner)
    parameters = tuple(p.replace(annotation=hints.get(p.name, p.annotation)) for p in signature.parameters.values())
    unwrapped = inspect.unwrap(func)
    asynchronous = inspect.iscoroutinefunction(unwrapped) or inspect.iscoroutinefunction(getattr(unwrapped, "__call__", None))
    return _Call(parameters, hints.get("return", signature.return_annotation), asynchronous)


def _accepts(actual: _Call, expected: _Call) -> bool:
    """检查所有允许的位置参数数量，以及每个参数的逆变类型关系。"""
    actual_fixed = tuple(p for p in actual.parameters if p.kind != p.VAR_POSITIONAL)
    expected_fixed = tuple(p for p in expected.parameters if p.kind != p.VAR_POSITIONAL)
    actual_var = next((p for p in actual.parameters if p.kind == p.VAR_POSITIONAL), None)
    expected_var = next((p for p in expected.parameters if p.kind == p.VAR_POSITIONAL), None)
    actual_min = sum(p.default is p.empty for p in actual_fixed)
    expected_min = sum(p.default is p.empty for p in expected_fixed)
    if actual_min > expected_min:
        return False
    if actual_var is None and (expected_var is not None or len(actual_fixed) < len(expected_fixed)):
        return False
    for index, parameter in enumerate(expected_fixed):
        accepted = actual_fixed[index] if index < len(actual_fixed) else actual_var
        if accepted is None or not check_compatible(parameter.annotation, accepted.annotation):
            return False
    if expected_var:
        for accepted in (*actual_fixed[len(expected_fixed) :], actual_var):
            if accepted is not None and not check_compatible(expected_var.annotation, accepted.annotation):
                return False
    return True


def _dispatch_signatures(protocol: type, name: str):
    descriptor = inspect.getattr_static(protocol, name, None)
    if descriptor is None:
        return
    bound = isinstance(descriptor, classmethod)
    static = isinstance(descriptor, staticmethod)
    func = descriptor.__func__ if bound or static else descriptor
    if not callable(func):
        return
    for method in get_overloads(func) or (func,):
        signature = _signature(method, protocol)
        parameters = signature.parameters if static else signature.parameters[1:]
        if not parameters:
            continue
        keys = _normalize(parameters[0].annotation)
        if get_origin(keys) is not Literal:
            continue
        positional = tuple(p for p in parameters[1:] if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL))
        for key in get_args(keys):
            if isinstance(key, str):
                yield key, _Call(positional, signature.result, signature.asynchronous)


class TypeProtocol:
    """比较已注册的适配器与 Event 的声明，未声明的项默认通过。

    只检查双方共有的键，不负责判断适配器是否实现了某个功能。
    属性检查取值类型；send 只检查第一个消息参数；call 只检查适配器
    签名中 / 之前的位置参数。平台提供的关键字参数不参与比较。
    """

    def __init__(self) -> None:
        self._send: dict[str, Any] = {}
        self._call: dict[str, _Call] = {}

    def __bool__(self) -> bool:
        return bool(self._send or self._call)

    def check(self, protocol: type | None) -> bool:
        if protocol is None:
            return True
        try:
            return self._check(protocol)
        except (NameError, TypeError, ValueError, AttributeError, RecursionError) as e:
            logger.warning("Cannot resolve protocol %r: %s", protocol, e)
            return False

    def _check(self, protocol: type) -> bool:

        def reject(kind: str, key: str, actual: Any, expected: Any) -> bool:
            logger.warning(f'{kind}[{key}] provides "{actual}", but protocol requires "{expected}".')
            return False

        fields = _fields(protocol)
        for key, expected in fields.items():
            if not key.startswith("_") and key in self._call:
                actual = self._call[key]
                if not _accepts(actual, _Call((), expected)) or not check_compatible(actual.value_type, expected):
                    return reject("property", key, actual.value_type, expected)
        # @property 的返回注解与类字段具有相同的取值语义。
        for base in protocol.__mro__:
            for key, descriptor in vars(base).items():
                if key.startswith("_") or key not in self._call or not isinstance(descriptor, property):
                    continue
                if inspect.getattr_static(protocol, key) is not descriptor or descriptor.fget is None:
                    continue
                expected = _signature(descriptor.fget, protocol).result
                actual = self._call[key]
                if not _accepts(actual, _Call((), expected)) or not check_compatible(actual.value_type, expected):
                    return reject("property", key, actual.value_type, expected)
        for key, expected in _dispatch_signatures(protocol, "call"):
            if key in self._call:
                actual = self._call[key]
                # 零参数 call 是属性的另一种获取方式，沿用字段声明的值域。
                # 例如 Event.flat_context 允许 None，而同名 call 重载未包含它。
                if not expected.parameters and key in fields:
                    continue
                if not _accepts(actual, expected) or not check_compatible(actual.return_type, expected.return_type):
                    return reject("call", key, actual, expected)
        for key, expected in _dispatch_signatures(protocol, "send"):
            if key in self._send and expected.parameters:
                message_type = expected.parameters[0].annotation
                if not check_compatible(message_type, self._send[key]):
                    return reject("send", key, self._send[key], message_type)
        return True

    def register_send(self, key: str, send: abc.Callable) -> None:
        parameters = _signature(send).parameters
        message = next(
            (p for p in parameters if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)),
            None,
        )
        self._send[key] = message.annotation if message else _EMPTY

    def register_call(self, key: str, call: abc.Callable) -> None:
        signature = _signature(call)
        parameters = tuple(p for p in signature.parameters if p.kind == p.POSITIONAL_ONLY)
        self._call[key] = _Call(parameters, signature.result, signature.asynchronous)
