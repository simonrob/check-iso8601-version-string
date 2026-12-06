import argparse
import ast
import datetime
import re
import sys
import warnings
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple, Union

__package_version__ = '2026.12.06'  # YYYY.MM.DD - read by pyproject.toml, so must be a plain string (not calculated)
__version__ = __package_version__.replace('.', '-')  # ISO 8601 (YYYY-MM-DD)

VERSION_VARIABLE = '__version__'
VERSION_MATCHER = re.compile(r'(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})', re.ASCII)  # ISO 8601 (YYYY-MM-DD)

# `__version__` is sometimes calculated from other values rather than being a plain string. For example:
#   RELEASE_DATE = '2026.11.19'
#   __version__ = RELEASE_DATE.replace('.', '-')
# this hook runs on files from any repository its users work with, so it must never execute their code - instead, we allow a tiny subset of expressions
ALLOWED_TYPES = (str, int, list, tuple)
MAX_SIZE = 1000  # the maximum total size of any value (string characters plus list/tuple items, including nested ones), and of string method arguments
MAX_INTEGER = 10 ** 12  # far larger than any date component
MAX_STEPS = 10000  # the maximum number of expressions (including each comprehension iteration) evaluated for a single assignment
FUNCTIONS = {'int': int, 'str': str}
STRING_METHODS = {'join', 'split', 'rsplit', 'replace', 'strip', 'lstrip', 'rstrip', 'zfill', 'lower', 'upper'}
PERCENT_FORMAT = re.compile(r'%(?:%|[#0 +-]*\d{0,2}(?:\.\d{1,2})?[diouxXs])', re.ASCII)  # e.g., %s or %02d, but not %*d or %(name)s or %999999d
FORMAT_SPEC = re.compile(r'[#0 +-]*\d{0,2}(?:\.\d{1,2})?[doxXs]?', re.ASCII)  # e.g., 02d (for f-strings)
LITERAL_NODES = (ast.Constant,)  # type: Tuple[type, ...]
if sys.version_info < (3, 8):
    # noinspection deprecation
    LITERAL_NODES += (ast.Str, ast.Num, ast.NameConstant)  # literals are not yet ast.Constant before Python 3.8
UNKNOWN = object()  # marks a name that is assigned in a way we do not evaluate
DELETED = object()  # marks a name that is deleted (`del name`)

Assignment = Tuple[str, Any, int]  # (name, value expression or UNKNOWN, line number)


class UnsupportedExpression(Exception):
    pass


def _check_value(value: Any) -> Any:
    """Returns `value` if it is of an allowed type and size, raising UnsupportedExpression otherwise"""
    _measure(value, [MAX_SIZE])
    return value


def _measure(value: Any, remaining: List[int]) -> None:
    """Subtracts the size of `value` from `remaining`, stopping as soon as the limit is exceeded (so this is always quick, even for a value that
    contains many references to the same large list)"""
    value_type = type(value)
    if value_type not in ALLOWED_TYPES:  # note: deliberately not isinstance(), which would allow subclasses (and bool)
        raise UnsupportedExpression('unsupported type: %s' % value_type.__name__)
    if value_type is int:
        if abs(value) > MAX_INTEGER:
            raise UnsupportedExpression('integer too large')
        remaining[0] -= 1
    else:
        remaining[0] -= len(value)
    if remaining[0] < 0:
        raise UnsupportedExpression('value too large')
    if value_type in (list, tuple):
        for item in value:
            _measure(item, remaining)


class _Interpreter:
    def __init__(self) -> None:
        self.steps = MAX_STEPS  # a new interpreter (and so a new budget) is used for each assignment

    def step(self) -> None:
        self.steps -= 1
        if self.steps < 0:
            raise UnsupportedExpression('expression too complex')

    def evaluate(self, node: ast.AST, scope: Dict[str, Any]) -> Any:
        """Evaluates `node` using only the values in `scope`, raising an exception (of any type) if this is not possible"""
        self.step()
        return _check_value(self._evaluate_node(node, scope))

    def _evaluate_node(self, node: ast.AST, scope: Dict[str, Any]) -> Any:
        if isinstance(node, LITERAL_NODES):
            return ast.literal_eval(node)

        if isinstance(node, ast.Name):
            return scope[node.id]

        if isinstance(node, (ast.Tuple, ast.List)):
            items = [self.evaluate(item, scope) for item in node.elts]
            return tuple(items) if isinstance(node, ast.Tuple) else items

        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            operand = self.evaluate(node.operand, scope)
            if type(operand) is not int:
                raise UnsupportedExpression('unsupported operand')
            return -operand

        if isinstance(node, ast.BinOp):
            left = self.evaluate(node.left, scope)
            right = self.evaluate(node.right, scope)
            if isinstance(node.op, ast.Add) and type(left) is type(right):
                return left + right  # both are within MAX_SIZE, so the result is bounded (and is then checked again)
            if isinstance(node.op, ast.Mod) and type(left) is str:
                if PERCENT_FORMAT.sub('', left).count('%'):
                    raise UnsupportedExpression('unsupported format string: %s' % left)
                return left % right  # the format string and arguments are bounded, and widths have at most two digits, so the result is too
            raise UnsupportedExpression('unsupported operator: %s' % type(node.op).__name__)

        if isinstance(node, ast.JoinedStr):  # f-strings
            return ''.join(self.evaluate(part, scope) for part in node.values)

        if isinstance(node, ast.FormattedValue):
            value = self.evaluate(node.value, scope)
            if node.conversion == ord('s'):
                value = str(value)
            elif node.conversion == ord('r'):
                value = repr(value)
            elif node.conversion == ord('a'):
                value = ascii(value)
            spec = self.evaluate(node.format_spec, scope) if node.format_spec else ''
            if not FORMAT_SPEC.fullmatch(spec):
                raise UnsupportedExpression('unsupported format specifier: %s' % spec)
            return format(value, spec)

        if isinstance(node, ast.Subscript):
            value = self.evaluate(node.value, scope)
            index = node.slice
            # noinspection deprecation
            if sys.version_info < (3, 9) and isinstance(index, ast.Index):
                index = index.value  # type: ignore[attr-defined]  # subscripts are wrapped in ast.Index before Python 3.9
            if isinstance(index, ast.Slice):
                bounds = [self.evaluate(part, scope) if part else None for part in (index.lower, index.upper, index.step)]
                if any(bound is not None and type(bound) is not int for bound in bounds):
                    raise UnsupportedExpression('unsupported slice')
                return value[slice(*bounds)]
            position = self.evaluate(index, scope)
            if type(position) is not int:
                raise UnsupportedExpression('unsupported index')
            return value[position]

        if isinstance(node, ast.Call):
            if node.keywords or any(isinstance(argument, ast.Starred) for argument in node.args):
                raise UnsupportedExpression('unsupported call arguments')
            arguments = [self.evaluate(argument, scope) for argument in node.args]
            if isinstance(node.func, ast.Name) and node.func.id in FUNCTIONS and node.func.id not in scope:
                return FUNCTIONS[node.func.id](*arguments)
            if isinstance(node.func, ast.Attribute) and node.func.attr in STRING_METHODS:
                target = self.evaluate(node.func.value, scope)
                if type(target) is not str or any(type(argument) is int and argument > MAX_SIZE for argument in arguments):
                    raise UnsupportedExpression('unsupported method call')
                return getattr(target, node.func.attr)(*arguments)
            raise UnsupportedExpression('unsupported function')

        if isinstance(node, (ast.GeneratorExp, ast.ListComp)):  # both evaluate to a list (which is fine for use with, e.g., str.join())
            results = []  # type: List[Any]
            self._evaluate_comprehension(node.elt, node.generators, dict(scope), results)
            return results

        raise UnsupportedExpression('unsupported syntax: %s' % type(node).__name__)

    def _evaluate_comprehension(self, element: ast.expr, generators: List[ast.comprehension], scope: Dict[str, Any], results: List[Any]) -> None:
        generator, remaining = generators[0], generators[1:]
        if generator.ifs or getattr(generator, 'is_async', False) or not isinstance(generator.target, ast.Name):
            raise UnsupportedExpression('unsupported comprehension')
        iterable = self.evaluate(generator.iter, scope)
        if type(iterable) is int:
            raise UnsupportedExpression('cannot iterate over an integer')
        for item in iterable:
            self.step()  # each iteration counts, so that, e.g., `[a for a in x for b in x for c in '']` cannot run for long while producing nothing
            scope[generator.target.id] = item
            if remaining:
                self._evaluate_comprehension(element, remaining, scope, results)
            else:
                results.append(self.evaluate(element, scope))
            if len(results) > MAX_SIZE:
                raise UnsupportedExpression('value too large')


BLOCK_FIELDS = ('body', 'orelse', 'handlers', 'finalbody', 'cases')  # fields that contain nested statements (or except handlers / match cases)

COMPREHENSIONS = (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)
NAMED_EXPRESSION = getattr(ast, 'NamedExpr', None)  # `:=` (Python 3.8+)
NAMED_NODES = tuple(getattr(ast, name) for name in ('ExceptHandler', 'MatchAs', 'MatchStar', 'MatchMapping') if hasattr(ast, name))


def _bound_names(node: ast.AST, in_comprehension: bool = False) -> Iterator[str]:
    """Yields the names that `node` (re)binds in the scope it appears in - i.e., not names that are local to a nested function, class, lambda or
    comprehension (other than `:=`, which binds a comprehension's enclosing scope)"""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        if not isinstance(node, ast.Lambda):
            yield node.name
        outer_parts = list(getattr(node, 'decorator_list', []))  # the parts that are evaluated in the enclosing scope (which could contain `:=`)
        if isinstance(node, ast.ClassDef):
            outer_parts += node.bases + [keyword.value for keyword in node.keywords]
        else:
            outer_parts += node.args.defaults + [default for default in node.args.kw_defaults if default]
        for part in outer_parts:
            yield from _bound_names(part)
        return

    if NAMED_EXPRESSION and isinstance(node, NAMED_EXPRESSION):
        yield node.target.id  # type: ignore[attr-defined]
        yield from _bound_names(node.value, in_comprehension)  # type: ignore[attr-defined]  # (not the target, which would be a duplicate)
        return
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and not in_comprehension:  # (`del` is handled in _iterate_assignments)
        yield node.id
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        for alias in node.names:
            yield (alias.asname or alias.name).split('.')[0]
        return
    elif isinstance(node, NAMED_NODES) and isinstance(getattr(node, 'name', None), str):  # `except ... as name`; match patterns `case x`, `case [*x]`
        yield getattr(node, 'name')
    elif isinstance(node, NAMED_NODES) and isinstance(getattr(node, 'rest', None), str):  # match pattern `case {**x}`
        yield getattr(node, 'rest')

    for child in ast.iter_child_nodes(node):
        yield from _bound_names(child, in_comprehension or isinstance(node, COMPREHENSIONS))


def _iterate_assignments(statements: Sequence[ast.AST]) -> Iterator[Assignment]:
    """Yields each simple assignment in source order, including those nested inside blocks such as `if` or `try`. Names that are bound in any other
    way (e.g., `+=`, tuple unpacking, `for` loops, imports, or function definitions) are yielded with the value UNKNOWN, and deleted names with the
    value DELETED, so that any earlier value is not used. Names that are local to a function, class, lambda or comprehension are ignored"""
    for statement in statements:
        line_number = getattr(statement, 'lineno', 0)
        simple_targets = None  # type: Optional[List[ast.Name]]
        value = None  # type: Optional[ast.expr]
        if isinstance(statement, ast.Assign):
            names = [target for target in statement.targets if isinstance(target, ast.Name)]
            if len(names) == len(statement.targets):  # e.g., `a = b = ...`, but not `a, b = ...` (handled below, as UNKNOWN)
                simple_targets, value = names, statement.value
        elif isinstance(statement, ast.AnnAssign):
            if statement.value is None:
                continue  # an annotation without a value (e.g., `__version__: str`) does not bind the name
            if isinstance(statement.target, ast.Name):  # e.g., `__version__: str = '...'`
                simple_targets, value = [statement.target], statement.value

        if simple_targets is not None and value is not None:
            for name in _bound_names(value):  # i.e., `:=` (whose value we do not evaluate)
                yield name, UNKNOWN, line_number
            for target in simple_targets:
                yield target.id, value, line_number
            continue

        if isinstance(statement, ast.Delete):
            for target in statement.targets:
                for node in ast.walk(target):  # e.g., `del a, b` or `del (a, b)`
                    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Del):
                        yield node.id, DELETED, line_number

        # any other statement: first, the names bound by its own parts (e.g., a `for` loop's target, an import, or a function's name), then any
        # nested statements, in order
        blocks = [getattr(statement, field, None) or [] for field in BLOCK_FIELDS]
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            blocks = []  # (nested scopes - _bound_names handles their names)
            own_parts = [statement]  # type: List[ast.AST]
        else:
            nested = {id(child) for block in blocks for child in block}
            own_parts = [child for child in ast.iter_child_nodes(statement) if id(child) not in nested]
            if not any(blocks):
                own_parts = [statement]  # e.g., `import x`, whose names are attributes of the statement itself rather than of a child node
        for part in own_parts:
            for name in _bound_names(part):
                yield name, UNKNOWN, line_number

        for block in blocks:
            for child in block:
                if isinstance(child, ast.stmt):
                    yield from _iterate_assignments([child])
                else:  # an except handler or match case: the names it binds (`except ... as name`, or a match pattern), then its body
                    child_line_number = getattr(child, 'lineno', line_number)
                    if isinstance(child, ast.ExceptHandler):
                        if child.name:
                            yield child.name, UNKNOWN, child_line_number
                        parts = [child.type]  # type: List[Optional[ast.AST]]
                    else:
                        parts = [getattr(child, 'pattern'), getattr(child, 'guard')]
                    for handler_part in parts:
                        for name in _bound_names(handler_part) if handler_part else []:
                            yield name, UNKNOWN, child_line_number
                    yield from _iterate_assignments(child.body)


def find_versions(source: Union[bytes, str], filename: str = '<unknown>', include_unknown: bool = False) -> List[Tuple[int, Any]]:
    """Returns (line number, value) for each assignment to `__version__` whose value can be determined without running the module. Values that
    cannot be determined are skipped, unless `include_unknown` is True, in which case they are included with the value UNKNOWN"""
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')  # e.g., SyntaxWarning for invalid escape sequences - these are about the file, not our check
        tree = ast.parse(source, filename=filename)

    namespace = {}  # type: Dict[str, Any]
    versions = []  # type: List[Tuple[int, Any]]
    for name, value, line_number in _iterate_assignments(tree.body):
        if name == '*':  # `from x import *` could rebind any name, so nothing earlier can be relied upon
            namespace.clear()
            continue
        if value is UNKNOWN or value is DELETED:
            namespace.pop(name, None)
        else:
            # noinspection broad-exception
            try:
                namespace[name] = _Interpreter().evaluate(value, namespace)
            except Exception:  # anything we can't evaluate (including runtime errors) is simply unknown
                namespace.pop(name, None)
        if name == VERSION_VARIABLE and value is not DELETED:
            if name in namespace:
                versions.append((line_number, namespace[name]))
            elif include_unknown:
                versions.append((line_number, UNKNOWN))
    return versions


def check_file(filename: str, today: datetime.date, strict: bool = False) -> List[str]:
    """Returns a list of error messages (empty if the file is valid or contains no date-based version string). If `strict` is True, every assignment
    to `__version__` must be an ISO 8601 date that can be determined (rather than these being ignored)"""
    with open(filename, 'rb') as input_file:
        source = input_file.read()

    try:
        versions = find_versions(source, filename, include_unknown=strict)
    except (SyntaxError, ValueError, RecursionError, MemoryError):  # e.g., invalid syntax, or very deeply nested expressions
        return []  # not our job to validate Python syntax (other hooks, such as `check-ast`, will do that)

    errors = []
    for line_number, version in versions:
        if version is UNKNOWN:  # (only possible in strict mode)
            errors.append('%s:%d: %s could not be determined (it must be a string, or calculated using only the operations supported by this tool, '
                          'from values in the same file)' % (filename, line_number, VERSION_VARIABLE))
            continue

        location = '%s:%d: %s = %r' % (filename, line_number, VERSION_VARIABLE, version)
        date_match = VERSION_MATCHER.fullmatch(version) if isinstance(version, str) else None
        if not date_match:
            if strict:
                errors.append('%s: not an ISO 8601 (YYYY-MM-DD) version string' % location)
            continue  # not a date-based version string (e.g., '1.2.3')

        try:
            parsed_date = datetime.date(*(int(date_match.group(part)) for part in ('year', 'month', 'day')))
        except ValueError:
            errors.append('%s: invalid date in ISO 8601 version string' % location)
            continue

        if parsed_date != today:
            errors.append('%s: ISO 8601 version string is not today (%s)' % (location, today.isoformat()))

    return errors


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description='Check that ISO 8601 version strings (in `%s`) are valid and set to today\'s date' % VERSION_VARIABLE)
    parser.add_argument('--strict', action='store_true',
                        help='fail if any assignment to `%s` cannot be determined, or is not an ISO 8601 date (rather than ignoring it)' % VERSION_VARIABLE)
    parser.add_argument('filenames', nargs='*')
    args = parser.parse_args(argv)

    today = datetime.date.today()
    return_code = 0
    for filename in args.filenames:
        for error in check_file(filename, today, strict=args.strict):
            print(error)
            return_code = 1

    return return_code


if __name__ == '__main__':
    raise SystemExit(main())
