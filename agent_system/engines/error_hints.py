"""Bilinen hata -> somut ipucu tablosu (yalnızca stdlib). Küçük modellerin tekrar tekrar düştüğü hatalar için.

Yeni ipucu eklemek: HINTS listesine (regex, ipucu_metni) çifti ekleyin.
"""
import re

HINTS: list = [
    (r"Invalid args for response field.*(?:is a valid Pydantic field type|response_model)|"
     r"FastAPIError.*response (?:field|model)",
     "HINT: response_model must be a Pydantic model; SQLAlchemy ORM classes cannot be used as response_model. "
     "Define a Pydantic schema (e.g. class TaskOut(BaseModel): ... with "
     "model_config = ConfigDict(from_attributes=True)) in a schemas file and use List[TaskOut]."),
    (r"not registered with this ['\"]?SQLAlchemy['\"]? instance|"
     r"working outside of application context|no application found",
     "HINT: Flask-SQLAlchemy needs one shared db = SQLAlchemy() created in a separate module, "
     "db.init_app(app) in the app factory, and every db call (create_all, queries, tests) inside "
     "`with app.app_context():`. Do not create a second SQLAlchemy(app) instance."),
    (r"no such table",
     "HINT: tables are missing on the connection the app/test uses. Call Base.metadata.create_all(engine) "
     "(or db.create_all()) BEFORE the tests on the SAME engine/connection; for sqlite :memory: use "
     "create_engine(url, connect_args={'check_same_thread': False}, poolclass=StaticPool) and override the "
     "get_db dependency with that engine."),
    (r"(?:ImportError|ModuleNotFoundError).*httpx|requires the httpx",
     "HINT: starlette/fastapi TestClient needs its HTTP client package (httpx, or httpx2 on new starlette). "
     "The harness installs the package named in the error and adds it to requirements.txt; do not rewrite tests to avoid TestClient."),
    (r"unable to open database file",
     "HINT: sqlite3.connect() takes a FILE PATH, not a SQLAlchemy URL. Never pass 'sqlite:///x.db' to "
     "sqlite3.connect; strip the 'sqlite:///' prefix (or keep one plain path setting) and make sure the "
     "parent directory exists. Tests should pass a tmp_path file path."),
    (r"expected str, bytes or os\.PathLike object, not (?:Connection|Cursor|Engine|Session)",
     "HINT: a database CONNECTION object was passed where a file PATH is expected (e.g. connect(conn) or "
     "sqlite3.connect(conn)). If a fixture already returns a connection, use it directly; only call "
     "connect() with a path such as str(tmp_path / 'test.db')."),
    (r"(?:No such file or directory|[Nn]ot found|bulunamad\w*)[:\s]+['\"]?[^'\"\n]*,[^'\"\n]*(?:\\n|\n)",
     "HINT: the 'path' passed to the code is actually file CONTENT (CSV/text with commas and newlines), so the "
     "file is never found and the result is empty. The fixture must write the content to a file "
     "(e.g. p = tmp_path / 'data.csv'; p.write_text(content)) and return str(p), not the content string."),
    (r"\bmain\(\) takes 0 positional arguments but \d+ (?:was|were) given",
     "HINT: the tests call main() with arguments, but main reads sys.argv. Give it an optional parameter and keep "
     "the command line as the fallback: `def main(argv=None):` then `argv = sys.argv[1:] if argv is None else "
     "list(argv) if isinstance(argv, (list, tuple)) else [argv]` and use argv[0] instead of sys.argv[1]. "
     "On bad input return a non-zero code or raise what the test expects instead of sys.exit() when argv is given."),
    (r"error: unrecognized arguments: (?!-)",
     "HINT: argparse received values it has no argument for (the words after 'unrecognized arguments:'). "
     "The test passes them on purpose, so declare them: e.g. `parser.add_argument('text', nargs='*')` for "
     "`add <text>`, `parser.add_argument('id', type=int, nargs='?')` for `done <id>`, or one subparser per "
     "command with its own arguments. Then read them from `args` (' '.join(args.text), args.id), never from sys.argv."),
    (r"SystemExit: 2\b|error: (?:the following arguments are required|unrecognized arguments)",
     "HINT: argparse read pytest's own command line (sys.argv) and exited with code 2. Make the parser accept an "
     "explicit list: `def parse_args(argv=None): return parser.parse_args(argv)` / `def main(argv=None)`, and in "
     "tests call it with the arguments, e.g. parse_args([str(log_file)]) or main([str(path)])."),
    (r"Unknown format code '\w' for object of type 'str'|'(?:float|int|str)' object has no attribute 'quantize'",
     "HINT: a value has the wrong type. Numbers read from CSV/log/text are str: convert them once at parse time "
     "(float(x) / int(x)); use Decimal(str(x)) before calling .quantize(), or use round(x, 2) with plain floats. "
     "Keep one numeric type through the whole code path."),
    (r"assert '\d+(?:\.\d+)?' == \d+(?:\.\d+)?\b|assert \d+(?:\.\d+)? == '\d+(?:\.\d+)?'",
     "HINT: a str is compared with a number (e.g. '200' == 200). Parse numeric fields with int()/float() in the "
     "parser so the returned data has the type the tests expect."),
    (r"cannot unpack non-iterable \w+ object",
     "HINT: a test or fixture unpacks a fixture as a tuple (e.g. `inv, path = inventory`) but that fixture "
     "returns ONE object. Use it directly (`inv = inventory`) or make the fixture return the tuple everywhere."),
    (r"^E\s+assert None == ",
     "HINT: the function returned None. Add an explicit `return` on every path (e.g. `return 0` at the end of "
     "main() on success) so callers get the value the tests expect."),
    (r"NameError: name '(\w+)' is not defined",
     "HINT: a name is used without being imported or defined in that file. Add the import at the top of the "
     "file that raises it (e.g. `from flask import Blueprint`, `from sqlalchemy.orm import sessionmaker`)."),
    (r"cannot import name ['\"]?(\w+)['\"]? from",
     "HINT: the imported name does not exist in that module. Check the STATIC-IMPORT-CHECK section for the names "
     "the provider module really defines, then fix the import (or define the name) — do not guess."),
    (r"ImportError while loading conftest|from conftest import|import conftest|cannot import name .* from 'conftest'",
     "HINT: Never import from conftest; fixtures are injected by name as test function parameters; "
     "move shared helpers to tests/helpers.py or define them as fixtures."),
    (r"_AppCtxGlobals|flask/ctx\.py.*AttributeError|return g\.\w+",
     "HINT: flask.g is empty until your code stores something in it during a request. Write get_db() as "
     "`if 'db' not in g: g.db = sqlite3.connect(current_app.config['DATABASE'])` then `return g.db`, close it in "
     "@app.teardown_appcontext, and create tables in create_app with a plain sqlite3.connect(path) "
     "(or inside `with app.app_context():`), never by reading g.db there."),
    (r"orm_mode|from_attributes|'orm_mode' has been renamed",
     "HINT: Pydantic v2: replace `class Config: orm_mode = True` with "
     "`model_config = ConfigDict(from_attributes=True)` (from pydantic import ConfigDict); "
     "use .model_validate()/.model_dump() instead of .from_orm()/.dict()."),
    (r"ECONNREFUSED (?:::1|127\.0\.0\.1|localhost):(?:80|0)\b",
     "HINT: the test sends requests to port 80/0, so nothing is listening. After server.listen(0, ...) read the "
     "real port with server.address().port (inside before(), after listen finished) and build URLs from that; "
     "start the server in before() and close it in after() of the SAME describe that holds the tests."),
    (r"ECONNREFUSED (?:::1|127\.0\.0\.1|localhost):(?:3[3-9]|[4-6]\d)\d{3}\b",
     "HINT: the request went to the random port from listen(0), but the server was already closed (or not yet "
     "listening). Typical cause: server.close() written right after describe()/test() calls; those only REGISTER "
     "tests, they run later. Start the server in before() (await the 'listening' event) and close it in after() "
     "of the same describe; never call close() at the end of a function that only registers tests."),
    (r"Read-only file system|EROFS",
     "HINT: tests run in a sandbox: only the project folder and a temporary directory are writable. Write files "
     "under pytest's tmp_path / tempfile.mkdtemp(), Go's t.TempDir(), Node's fs.mkdtempSync(os.tmpdir()), or inside "
     "the project; never write to the home directory or system paths."),
    (r"test timed out after \d+ms",
     "HINT: the test never finishes: it awaits something that never happens. Typical causes: waiting for the "
     "'listening' event without calling server.listen(...), a promise that is never resolved, or a server/"
     "socket that is never closed. Start the server in before() with `await new Promise(r => server.listen(0, r))` "
     "and close it in after()."),
]


def get_hints(error_text: str, limit: int = 3) -> list:
    """Hata metnine uyan ipuçlarını (tekrarsız, en çok `limit`) döner."""
    out = []
    for pattern, hint in HINTS:
        try:
            if re.search(pattern, error_text or "", re.IGNORECASE | re.DOTALL | re.MULTILINE) and hint not in out:
                out.append(hint)
        except re.error:
            continue
        if len(out) >= limit:
            break
    try:   # üçüncü taraf paket hatası: resmi kayıttan (PyPI/npm/Go proxy) kısa bilgi
        from package_lookup import package_hints
        out += [h for h in package_hints(error_text) if h not in out]
    except Exception:
        pass
    return out


def append_hints(error_text: str) -> str:
    """error_text'in sonuna uygun ipuçlarını ekler (ipucu yoksa değişmeden döner; çift eklemez)."""
    if "## KNOWN ERROR HINTS" in (error_text or ""):
        return error_text
    hints = get_hints(error_text)
    if not hints:
        return error_text
    return f"{error_text}\n\n## KNOWN ERROR HINTS\n" + "\n".join(hints)
