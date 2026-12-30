"""Evaluate the ports spec's restricted when grammar against one Python runtime."""
import operator
import re

from packaging.version import Version


_FIELDS = {
    'runtime': 'key', 'runtime_name': 'name', 'runtime_version': 'version',
    'abi_generation': 'abi_generation', 'api_level': 'api_level', 'arch': 'arch',
}
_OPS = {'==': operator.eq, '!=': operator.ne, '<': operator.lt, '<=': operator.le,
        '>': operator.gt, '>=': operator.ge}
_TOKEN = re.compile(r'\s+|[A-Za-z_][A-Za-z_0-9]*|==|!=|<=|>=|[<>()]|-?[0-9]+|"[^"]*"')


def _tokens(expr):
    pos = 0
    while pos < len(expr):
        match = _TOKEN.match(expr, pos)
        if not match:
            raise ValueError(f'invalid when token at offset {pos}')
        pos = match.end()
        if not match[0].isspace():
            yield match[0]


def _compare(variable, op, literal, runtime):
    if variable not in _FIELDS or op not in _OPS or literal is None:
        raise ValueError(f'invalid when comparison: {variable} {op} {literal}')
    actual = runtime.get(_FIELDS[variable])
    if variable in ('api_level', 'abi_generation'):
        if not re.fullmatch(r'-?[0-9]+', literal):
            raise ValueError(f'when: {variable} requires an integer')
        # An unknown level does not match even a != comparison.
        return type(actual) is int and _OPS[op](actual, int(literal))
    if not literal.startswith('"'):
        raise ValueError(f'when: {variable} requires a double-quoted string')
    value = literal[1:-1]
    if variable == 'runtime_version':
        return _OPS[op](Version(actual), Version(value))
    if op not in ('==', '!='):
        raise ValueError(f'when: {variable} only supports == and !=')
    return _OPS[op](actual, value)


def matches_when(expr: str, runtime: dict) -> bool:
    """Parse and check every branch, including those not needed for the result."""
    if not isinstance(expr, str):
        raise ValueError('when must be a string')
    tokens = _tokens(expr)
    current = next(tokens, None)

    def take():
        nonlocal current
        token = current
        current = next(tokens, None)
        return token

    def atom(depth):
        if current != '(':
            return _compare(take(), take(), take(), runtime)
        if depth >= 64:
            raise ValueError('when nesting exceeds 64 levels')
        take()
        result = expression(depth + 1)
        if take() != ')':
            raise ValueError('unclosed parenthesis in when')
        return result

    def conjunction(depth):
        result = atom(depth)
        while current == 'and':
            take()
            result &= atom(depth)
        return result

    def expression(depth):
        result = conjunction(depth)
        while current == 'or':
            take()
            result |= conjunction(depth)
        return result

    result = expression(0)
    if current is not None:
        raise ValueError(f'unexpected token in when: {current!r}')
    return result
