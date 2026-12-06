import contextlib
import datetime
import io
import os
import sys
import tempfile
import unittest

from check_iso8601_version_string import check_file, find_versions, main

TODAY = datetime.date.today()
ISO = TODAY.isoformat()  # e.g., 2026-01-05
DOTTED = '%d.%d.%d' % (TODAY.year, TODAY.month, TODAY.day)  # e.g., 2026.1.5
LARGE_LIST = 'x ' * 400  # `'%s'.split() % LARGE_LIST` is a list that is within the size limits (see test_large_list_is_allowed)


class TestCheckISO8601VersionString(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = os.path.join(self.directory.name, 'example.py')

    def check(self, source, strict=False):
        with open(self.path, 'w', encoding='utf-8') as output_file:
            output_file.write(source)
        errors = check_file(self.path, TODAY, strict=strict)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            return_code = main((['--strict'] if strict else []) + [self.path])
        return errors, return_code, output.getvalue()

    def test_valid(self):
        for source in (
                "__version__ = '%s'  # ISO 8601 (YYYY-MM-DD)\n" % ISO,
                '__version__ = "%s"\n' % ISO,
                "__version__: str = '%s'\n" % ISO,
                "if True:\n    __version__ = '%s'\n" % ISO,
                "try:\n    pass\nexcept ImportError:\n    __version__ = '%s'\n" % ISO,
                "__version__ = (\n    '%s'\n)\n" % ISO,
                "RELEASE_DATE = '%s'\n__version__ = RELEASE_DATE.replace('.', '-')\n" % TODAY.strftime('%Y.%m.%d'),
                "_release = (%d, %d, %d)\n__version__ = '%%04d-%%02d-%%02d' %% _release\n" % (
                        TODAY.year, TODAY.month, TODAY.day),
                "parts = '%s'.split('.')\n__version__ = '-'.join('%%02d' %% int(part) for part in parts)\n" % DOTTED,
                "year = %d\n__version__ = f'{year}-%02d-%02d'\n" % (TODAY.year, TODAY.month, TODAY.day),
                "__version__ = '1.2.3'\n",  # not date-based - ignored
                "RELEASE_DATE = '2000.1.1'\n",  # only __version__ itself is checked
                "__version__ = importlib.metadata.version('example')\n",  # cannot be determined - ignored
                "version = '2000-01-01'\n",  # not the variable we check
                "def f():\n    __version__ = '2000-01-01'\n",  # function scope
                "this is not valid python = '2000-01-01'\n",  # left for other hooks to report
                ''):
            with self.subTest(source=source):
                self.assertEqual(self.check(source), ([], 0, ''))

    def test_invalid(self):
        for source, message in (
                ("__version__ = '2000-01-01'\n", 'not today'),
                ("__version__ = '2000-13-01'\n", 'invalid date'),
                ("RELEASE_DATE = '2000.01.01'\n__version__ = RELEASE_DATE.replace('.', '-')\n", 'not today'),
                ("RELEASE_DATE = '2000.02.30'\n__version__ = RELEASE_DATE.replace('.', '-')\n", 'invalid date'),
                ("__version__ = '%s'\n__version__ = '2000-01-01'\n" % ISO, 'not today')):
            with self.subTest(source=source):
                errors, return_code, output = self.check(source)
                self.assertEqual(len(errors), 1)
                self.assertIn(message, errors[0])
                self.assertEqual(return_code, 1)
                self.assertIn(message, output)

    def test_calculated_value(self):
        source = "RELEASE_DATE = '2026.11.19'\n__version__ = RELEASE_DATE.replace('.', '-')\n"
        self.assertEqual(find_versions(source), [(2, '2026-11-19')])

    def test_unsafe_expressions_not_evaluated(self):
        unsafe = os.path.join(self.directory.name, 'unsafe')
        sources = [
            "import os\n__version__ = os.system('echo unsafe')\n",  # unknown name (imports are never evaluated)
            "__version__ = open(%r, 'w').write('x')\n" % unsafe,  # builtin not on the allowlist
            "__version__ = __import__('os').system('echo unsafe')\n",
            "__version__ = ''.__class__.__mro__[1].__subclasses__()\n",  # private attribute access
            "__version__ = [c for c in ().__class__.__base__.__subclasses__()]\n",
            "__version__ = (lambda: 1)()\n",  # unsupported syntax
            "def f():\n    return '2000-01-01'\n__version__ = f()\n",  # functions are never evaluated
            # escape via a generator's frame, which worked against an earlier `eval()`-based approach - every attribute here is public
            "box = []\n"
            "g = (box[0].gi_frame.f_back.f_back.f_globals['__builtins__']['open'](%r, 'w') for _ in [1])\n"
            "appended = box.append(g)\n"
            "__version__ = list(g)[0]\n" % unsafe,
            "__version__ = '{0.__class__}'.format('')\n",  # str.format can traverse attributes, so is not allowed
            "f = len\n__version__ = f('x')\n",  # builtins cannot be referenced as values
            "__version__ = 'x'.encode()\n",  # only allowlisted methods (and only on strings)
            "__version__ = ['2000-01-01'].pop()\n",
            "__version__ = '2000-01-01' if True else ''\n",  # unsupported syntax (deliberately minimal)
            "__version__ = '%s' % None\n",  # only str, int, list and tuple values exist
            # resource exhaustion
            "__version__ = 'x' * 10 ** 10\n",
            "__version__ = '%0999999999d' % 1\n",
            "__version__ = '%0*d' % (999999999, 1)\n",
            "w = 999999999\n__version__ = f'{1:0{w}d}'\n",
            "__version__ = 'x'.zfill(999999999)\n",
            "x = '%s' % ('x' * 999)\nx = x + x\n__version__ = x + x\n",
            "x = '%s'.split()\n__version__ = [a for a in x for b in x for c in x for d in '']\n" % LARGE_LIST,
            # nested values that are individually small, but enormous in total (or when converted to a string)
            "a = '%s'.split()\nb = [a for _ in a]\nc = [b for _ in b]\n__version__ = str(c)\n" % LARGE_LIST,
            "a = '%s'.split()\nb = [a for _ in a]\n__version__ = '%%s' %% b\n" % LARGE_LIST,
            # comprehensions nested inside each other's elements (which must share a single limit on the amount of work done)
            "x = '%s'.split()\n__version__ = [[[a for a in x] for b in x] for c in x]\n" % LARGE_LIST,
            "x = '%s'.split()\n__version__ = [''.join([''.join([c for c in x]) for b in x]) for a in x]\n" % LARGE_LIST,
        ]
        if sys.version_info >= (3, 8):
            sources.append('__version__ = (x := 1)\n')
        for source in sources:
            with self.subTest(source=source):
                self.assertEqual(find_versions(source), [])
        self.assertFalse(os.path.exists(unsafe))

    def test_large_list_is_allowed(self):
        # the resource exhaustion tests above rely on this list being allowed (otherwise they would pass without reaching the limits they test)
        self.assertEqual(find_versions("x = '%s'.split()\n__version__ = ''.join(x)\n" % LARGE_LIST), [(2, 'x' * 400)])
        self.assertEqual(find_versions("x = '%s'.split()\ny = [a for a in x for b in x[:20]]\n__version__ = y[0]\n" % LARGE_LIST), [])

    def test_rebound_names_are_unknown(self):
        # a name that is reassigned in a way we do not evaluate must not keep its earlier value (otherwise the result could be wrong)
        prefix = "RELEASE_DATE = '%s'\n" % ISO
        for statement in (
                "RELEASE_DATE += 'x'",
                "RELEASE_DATE, other = 'a', 'b'",
                "for RELEASE_DATE in ['a']:\n    pass",
                "import RELEASE_DATE",
                "from x import y as RELEASE_DATE",
                "def RELEASE_DATE():\n    pass",
                "class RELEASE_DATE:\n    pass",
                "with open('x') as RELEASE_DATE:\n    pass",
                "try:\n    pass\nexcept Exception as RELEASE_DATE:\n    pass",
                "del RELEASE_DATE",
                "from x import *",
                "RELEASE_DATE = unknown()",
                "if True:\n    RELEASE_DATE += 'x'"):
            with self.subTest(statement=statement):
                self.assertEqual(find_versions(prefix + statement + '\n__version__ = RELEASE_DATE\n'), [])
        if sys.version_info >= (3, 8):
            self.assertEqual(find_versions(prefix + "x = (RELEASE_DATE := 'a')\n__version__ = RELEASE_DATE\n"), [])
        if sys.version_info >= (3, 10):
            self.assertEqual(find_versions(prefix + "match 1:\n    case RELEASE_DATE:\n        pass\n__version__ = RELEASE_DATE\n"), [])
        self.assertEqual(find_versions(prefix + "def f():\n    pass\n__version__ = RELEASE_DATE\n"), [(4, ISO)])  # unrelated

    def test_names_in_nested_scopes_are_ignored(self):
        # names that are local to a function, class, lambda or comprehension do not affect the module-level value
        source = ("RELEASE_DATE = '%s'\n"
                  "def f():\n    RELEASE_DATE = 'a'\n    __version__ = 'b'\n"
                  "class C:\n    RELEASE_DATE = 'c'\n    __version__ = 'd'\n"
                  "x = [RELEASE_DATE for RELEASE_DATE in 'ef']\n"
                  "y = lambda RELEASE_DATE: RELEASE_DATE\n"
                  "__version__ = RELEASE_DATE\n" % ISO)
        self.assertEqual(find_versions(source), [(10, ISO)])
        for strict in (False, True):
            self.assertEqual(self.check(source, strict), ([], 0, ''))

        # ...except for `:=`, which binds a name in the enclosing scope, even inside a comprehension or decorator
        if sys.version_info >= (3, 8):
            self.assertEqual(find_versions("A = 'x'\ny = [(A := c) for c in 'ab']\n__version__ = A\n"), [])
        if sys.version_info >= (3, 9):
            self.assertEqual(find_versions("A = 'x'\n@(A := lambda f: f)\ndef f():\n    pass\n__version__ = A\n"), [])

    def test_strict(self):
        # valid in both modes
        for source in (
                "__version__ = '%s'\n" % ISO,
                "RELEASE_DATE = '%s'\n__version__ = RELEASE_DATE.replace('.', '-')\n" % TODAY.strftime('%Y.%m.%d'),
                "version = '1.2.3'\n",  # no __version__ at all
                "def f():\n    __version__ = '1.2.3'\n",  # not module-level
                "class C:\n    __version__ = importlib.metadata.version('x')\n",
                "__version__: str\n",  # an annotation without a value
                "__version__ = '%s'\ndel __version__\n" % ISO,
                "this is not valid python\n"):  # left for other hooks to report
            for strict in (False, True):
                with self.subTest(source=source, strict=strict):
                    self.assertEqual(self.check(source, strict), ([], 0, ''))

        # ignored normally, but errors in strict mode
        prefix = "__version__ = '%s'\n" % ISO  # (always valid, to check that only the line that follows is reported)
        statements = [
            ("__version__ = importlib.metadata.version('example')", 'could not be determined'),
            ("from ._version import __version__", 'could not be determined'),
            ("import __version__", 'could not be determined'),
            ("__version__ += ''", 'could not be determined'),
            ("__version__, other = 'a', 'b'", 'could not be determined'),
            ("for __version__ in []:\n    pass", 'could not be determined'),
            ("with open('x') as __version__:\n    pass", 'could not be determined'),
            ("try:\n    pass\nexcept Exception as __version__:\n    pass", 'could not be determined'),
            ("def __version__():\n    pass", 'could not be determined'),
            ("if True:\n    __version__ = unknown", 'could not be determined'),
            ("__version__ = '1.2.3'", 'not an ISO 8601'),
            ("__version__ = (2026, 1, 5)", 'not an ISO 8601'),
            ("__version__ = 20260105", 'not an ISO 8601'),
            ("__version__ = '%s'.replace('-', '/')" % ISO, 'not an ISO 8601'),
        ]
        if sys.version_info >= (3, 8):
            statements.append(("x = (__version__ := '%s')" % ISO, 'could not be determined'))
        if sys.version_info >= (3, 10):
            statements.append(("match 1:\n    case __version__:\n        pass", 'could not be determined'))
        for statement, message in statements:
            source = prefix + statement + '\n'
            with self.subTest(source=source):
                self.assertEqual(self.check(source), ([], 0, ''))
                errors, return_code, output = self.check(source, strict=True)
                self.assertEqual(len(errors), 1)
                self.assertNotIn(':1: ', errors[0])  # i.e., the (valid) first line is not reported
                self.assertIn(message, errors[0])
                self.assertEqual(return_code, 1)
                self.assertIn(message, output)

        # dates that are invalid or not today are errors in both modes
        for strict in (False, True):
            self.assertEqual(self.check("__version__ = '2000-01-01'\n", strict)[1], 1)

    def test_non_ascii_digits(self):
        self.assertEqual(self.check("__version__ = '%s'\n" % ISO.translate({ord(str(digit)): 0xFF10 + digit for digit in range(10)})),
                         ([], 0, ''))  # full-width digits are not a valid ISO 8601 date (so this is ignored, like any non-date version)

    def test_problem_files(self):
        self.assertEqual(self.check("x = '\\d'\n__version__ = '%s'\n" % ISO), ([], 0, ''))  # no SyntaxWarning (checked by the warnings filter)
        self.assertEqual(self.check('__version__ = ' + '(' * 100000 + '1' + ')' * 100000 + '\n'), ([], 0, ''))  # too deeply nested to parse
        self.assertEqual(self.check('__version__ = ' + '-' * 100000 + '1\n'), ([], 0, ''))

    def test_supported_expressions(self):
        for expression, expected in (
                ("'%04d-%02d-%02d' % (2026, 1, 5)", '2026-01-05'),
                ("'-'.join('%02d' % int(part) for part in '2026.1.5'.split('.'))", '2026-01-05'),
                ("'-'.join([part.zfill(2) for part in '2026.1.5'.split('.')])", '2026-01-05'),
                ("f'{2026}-{1:02d}-{5:02d}'", '2026-01-05'),
                ("'2026.01.05'.replace('.', '-')", '2026-01-05'),
                ("'v2026-01-05'[1:]", '2026-01-05'),
                ("'2026' + '-01-05'", '2026-01-05'),
                ("str(2026) + '-01-0' + str(int('5'))", '2026-01-05'),
                ("('2026', '01', '05')[-1]", '05')):
            with self.subTest(expression=expression):
                self.assertEqual(find_versions('__version__ = %s\n' % expression), [(1, expected)])


if __name__ == '__main__':
    unittest.main()
