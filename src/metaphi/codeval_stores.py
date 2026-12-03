"""The state a repository's code keeps, read from the tip in the profile's own pass over its files.

`Graph.read` takes each file once and answers its counts (`sync_refs`, `client_refs`) and flags (`ffi`, `migration`,
`bench`); what it saw of stores stays in the `Graph`. `Graph.stores` then names every store by an index and the files
that write and read it by their file ids. A store's name is read here and never sent.

A store is read only from what the code states outright:

    table       SQL in `.sql` files and in string literals of source files: CREATE and ALTER TABLE declare, INSERT,
                UPDATE, DELETE, MERGE, REPLACE, TRUNCATE and COPY FROM write, FROM and JOIN read. A migration
                declares and never writes. A named query (`-- name: X :exec`) is its `.sql` file's, and also each Go
                file's that calls a method `X` the checked-in generated code defines. A COBOL program's SQL is its
                `EXEC SQL ... END-EXEC` blocks.
    keyspace, queue, bucket, collection
                a call of a client the lockfiles name (`CALLS`) whose store is a string literal in the call.

Comments, tests, fixtures, vendored and generated files state nothing. A statement whose table is spliced in at run
time names none, and neither does an ORM, a query builder or a client whose store is a variable.
"""

from __future__ import annotations

import collections
import functools
import re
from typing import Any

from metaphi import codeval_schema as schema

_STORE = schema.defs()["Store"]["properties"]
MAX_STORES = next(x for x in schema.defs()["Profile"]["properties"]["stores"]["anyOf"] if "maxItems" in x)["maxItems"]
MAX_FILES = _STORE["writers"]["maxItems"]  # the files one store names as its writers, and as its readers

# -- a file's code and its string literals ----------------------------------------------------------------------------

_SLASH = r"//[^\n]*|/\*.*?\*/"
_QUOTED = r'"(?:\\.|[^"\\\n])*"'
_SINGLE = r"'(?:\\.|[^'\\\n])*'"
_TRIPLE = r'"""(?:\\.|[^\\])*?"""|' + r"'''(?:\\.|[^\\])*?'''"
TOKENS = {
    "c": re.compile(rf"{_SLASH}|{_QUOTED}|`[^`]*`|'(?:\\.|[^'\\\n]){{1,4}}'", re.DOTALL),
    "js": re.compile(rf"{_SLASH}|{_QUOTED}|`(?:\\.|[^`\\])*`|{_SINGLE}", re.DOTALL),
    "py": re.compile(rf"#[^\n]*|{_TRIPLE}|{_QUOTED}|{_SINGLE}", re.DOTALL),
    "rb": re.compile(rf"#[^\n]*|{_QUOTED}|{_SINGLE}", re.DOTALL),
}
"""Comments and string literals, by how a family of languages writes them."""
FAMILY = {
    **dict.fromkeys(
        ("go", "c", "h", "cc", "cpp", "cxx", "hpp", "hh", "java", "kt", "kts", "scala", "groovy", "cs", "rs", "swift"),
        "c",
    ),
    **dict.fromkeys(("js", "jsx", "mjs", "cjs", "ts", "tsx", "php"), "js"),
    "py": "py",
    **dict.fromkeys(("rb", "ex", "exs", "pl", "pm"), "rb"),
}
_CPP = ("c", "h", "cc", "cpp", "cxx", "hpp", "hh")
_JVM = ("java", "kt", "kts", "scala", "groovy")
_JS = ("js", "jsx", "mjs", "cjs", "ts", "tsx")


def strip(text: str, family: str) -> tuple[str, list[tuple[int, int, str]]]:
    """A file's code with its comments gone, and its string literals as (start, end, content) in that code."""
    parts, strings, last, n = [], [], 0, 0
    for m in TOKENS[family].finditer(text):
        token = m[0]
        parts.append(text[last : m.start()])
        n += m.start() - last
        last = m.end()
        if token[0] in "/#":
            token = "\n" * token.count("\n") or " "
        else:
            q = 3 if token[:3] in ('"""', "'''") else 1
            strings.append((n, n + len(token), token[q:-q]))
        parts.append(token)
        n += len(token)
    parts.append(text[last:])
    return "".join(parts), strings


# -- SQL --------------------------------------------------------------------------------------------------------------

_I = re.IGNORECASE | re.DOTALL
_NAME = r'(?:[`"\[]?[A-Za-z_][\w$]*[`"\]]?\.)?[`"\[]?[A-Za-z_][\w$]*[`"\]]?'
_SPLICED = r"%\[?\d*\]?[svdq]|\{[\w.]*\}|\$\{[^}]*\}|#\{[^}]*\}|__spliced__"  # a table named at run time
_N = rf"({_NAME}|{_SPLICED})"
_MORE = r"__spliced__|[%{$#]"  # what follows is spliced in
_TABLE = (
    r"\bCREATE\s+(?:(?:GLOBAL\s+|LOCAL\s+)?(?P<temp>TEMP|TEMPORARY)\s+|UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
)
WRITES = [
    re.compile(p, _I)
    for p in (
        rf"\b(?:INSERT\s+(?:OR\s+\w+\s+|IGNORE\s+)?|REPLACE\s+)INTO\s+{_N}\s*(?:\(|(?:VALUES|SELECT|DEFAULT|SET|WITH)\b|{_MORE})",
        rf"\bUPDATE\s+(?:ONLY\s+)?{_N}\s+(?:AS\s+\w+\s+|(?!SET\b)\w+\s+)?SET\s+(?:[\w`\"\[\].]+\s*=|\(|{_MORE})",
        rf"\bDELETE\s+FROM\s+(?:ONLY\s+)?{_N}\s*(?:(?:AS\s+)?\w+\s+)?(?:(?:WHERE|USING|RETURNING)\b|;|{_MORE})",
        rf"\bTRUNCATE\s+TABLE\s+(?:ONLY\s+)?{_N}",
        rf"\bMERGE\s+INTO\s+{_N}\s+(?:(?:AS\s+)?\w+\s+)?USING\b",
        rf"\bCOPY\s+{_N}\s*(?:\([^)]*\))?\s+FROM\b",
    )
]
READS = re.compile(rf"\b(DELETE\s+)?(?:FROM|JOIN)\s+(?:ONLY\s+)?{_N}", _I)
# DDL is read with what must follow the table's name (a column list, an action), so that a message about tables
# ("CREATE TABLE statements need a primary key") declares none.
DDL = re.compile(
    rf"{_TABLE}{_N}\s*(?:\(|(?:AS|LIKE)\b)|\bALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_N}\s+"
    rf"(?:RENAME\s+TO\s+{_N}|(?:ADD|DROP|ALTER|RENAME|MODIFY|CHANGE|ENABLE|DISABLE|OWNER|SET|ATTACH|DETACH|VALIDATE)\b)"
    rf"|\bDROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?{_N}",
    _I,
)
# Each write is read with what must follow it in SQL (a column list, VALUES, SET x =, WHERE), so that prose which
# begins like a statement ("Update the cache set", "Truncate long series", "delete from list") names no table.
STATEMENT = re.compile(
    r"\s*(?:/\*.*?\*/\s*|--[^\n]*\n\s*)*(?:WITH\s+\w+\s+AS\b|SELECT\s|INSERT\s+(?:OR\s+\w+\s+|IGNORE\s+)?INTO\s"
    r"|UPDATE\s+\S+\s+(?:\w+\s+)?SET\s|DELETE\s+FROM\s|CREATE\s+(?:TABLE|(?:UNIQUE\s+)?INDEX|TEMP)|ALTER\s+TABLE\s"
    r"|DROP\s+TABLE\s|TRUNCATE\s+TABLE\s|MERGE\s+INTO\s|REPLACE\s+INTO\s)",
    _I,
)
"""How a string literal that is SQL begins."""
QUOTED_SQL = re.compile(
    r"""["'`]\s*(?:--[^\n]*\n\s*)*(?:WITH|SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|TRUNCATE|MERGE|REPLACE)\s""",
    re.IGNORECASE,
)
"""Cheap: whether a file can hold such a literal at all. Most hold none and are not tokenised for it."""
GLUED = re.compile(r"\s*(?:\+|\.|\\)?\s*")  # two literals that are one: adjacent, concatenated, continued
SPLICED = re.compile(r"\s*[+.]\s*[\w.()\[\]]+\s*[+.]\s*")  # a value spliced between two literals
SQL_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
NOT_A_TABLE = frozenset(
    [
        "select",
        "set",
        "only",
        "lateral",
        "unnest",
        "where",
        "values",
        "table",
        "if",
        "the",
        "a",
        "an",
        "as",
        "on",
        "dual",
        "json_each",
        "jsonb_each",
        "generate_series",
        "information_schema",
        "pg_catalog",
        "excluded",
        "new",
        "old",
        "and",
        "or",
        "not",
        "null",
        "into",
        "from",
        "this",
        "that",
        "it",
        "to",
        "in",
        "of",
        "for",
        "with",
        "by",
        "is",
        "all",
        "each",
    ]
)
QUERY = re.compile(r"^--\s*name:\s*(\w+)\s*:\w+", re.MULTILINE)  # sqlc's marker over a named query
QUERY_METHOD = re.compile(r"^func \([^)]*\) (\w+)\(", re.MULTILINE)  # a method the generated Go defines
MIGRATIONS = re.compile(
    r"(^|/)(migrations?|migrate|db_migrations?|schema_migrations?|sql_migrations?|alembic|changelogs?|flyway|liquibase)/"
    r"|(^|/)V\d+(_\d+)*__[^/]+\.sql\Z",
    re.IGNORECASE,
)
ASIDE = re.compile(
    r"(^|/)(docs?|documentation|website|examples?|demos?|samples?|tutorials?|scripts?|tools?|hack|ci|dev_?tools|contrib"
    r"|packaging|bench|benches|benchmarks?|perf)/",
    re.IGNORECASE,
)
"""Folders beside the product (documentation, examples, tooling, benchmarks): their files state no store."""
DOWN = re.compile(r"(^|[._-])down([._-]|\Z)|undo|rollback", re.IGNORECASE)
DOWN_HALF = re.compile(r"--\s*\+goose\s+Down|--\s*migrate:down|--\s*\+migrate\s+Down", re.IGNORECASE)
MIGRATES = re.compile(
    r"\b(?:CREATE|ALTER|DROP)\s+(?:TABLE|(?:UNIQUE\s+)?INDEX|TYPE|VIEW|SEQUENCE|SCHEMA)\b|migrations\.Migration"
    r"|\bop\.\w+\(|ActiveRecord::Migration|\bknex\.schema\b|\bschema\.\w+Table\(|\bqueryInterface\.|\bSchema::",
    re.IGNORECASE,
)
"""What a source file in a migrations folder holds when it is a migration: DDL, or a migration framework's own calls.
A `.sql` file there is one whatever it holds."""


def _table(raw: str | None) -> str | None:
    """A table's name as every statement on it spells it: no quotes, no schema, lowercase. None for one spliced in."""
    if raw is None or re.fullmatch(_SPLICED, raw):
        return None
    name = re.sub(r'[`"\[\]]', "", raw).split(".")[-1].lower()
    return None if name in NOT_A_TABLE or not name[1:] else name


def tables(sql: str) -> tuple[set[str], set[str]]:
    """The tables one piece of SQL writes and reads."""
    sql = SQL_COMMENT.sub(" ", sql)
    wrote = {t for rx in WRITES for m in rx.finditer(sql) if (t := _table(m[1]))}
    return wrote, {t for m in READS.finditer(sql) if not m[1] and (t := _table(m[2]))}


def ddl(sql: str, drops: bool = False) -> list[tuple[str, str]]:
    """Each table a piece of SQL creates or alters (`+`) and, with `drops` (a migration's), drops or renames away
    (`-`), in order."""
    out = []
    for m in DDL.finditer(SQL_COMMENT.sub(" ", sql)):
        created, altered, renamed, dropped = (_table(x) for x in m.groups()[1:])
        if created and not m["temp"]:
            out.append(("+", created))
        elif renamed:
            out += [("-", altered), ("+", renamed)] if altered else [("+", renamed)]
        elif altered:
            out.append(("+", altered))
        elif dropped:
            out.append(("-", dropped))
    return [x for x in out if drops or x[0] == "+"]


def statements(code: str, strings: list[tuple[int, int, str]]) -> list[str]:
    """The string literals that are SQL, each joined with the literals it is concatenated with."""
    out, i = [], 0
    while i < len(strings):
        _, end, text = strings[i]
        i += 1
        if not STATEMENT.match(text):
            continue
        while i < len(strings):
            gap = code[end : strings[i][0]]
            if GLUED.fullmatch(gap):
                text += " " + strings[i][2]
            elif SPLICED.fullmatch(gap):
                text += " __spliced__ " + strings[i][2]
            else:
                break
            end = strings[i][1]
            i += 1
        out.append(text)
    return out


COBOL = ("cbl", "cob", "cpy")
EXEC_SQL = re.compile(r"\bEXEC\s+SQL\b(.*?)\bEND-EXEC\b", _I)
FREE_FORMAT = re.compile(r">>\s*SOURCE\s+(?:FORMAT\s+)?(?:IS\s+)?FREE", re.IGNORECASE)


def embedded(text: str) -> list[str]:
    """The SQL a COBOL file embeds, block by block. Fixed format: the code is columns 8 to 72, and a line with `*` or
    `/` in column 7 is a comment; free format: a comment runs from `*>`."""
    if FREE_FORMAT.search(text):
        code = re.sub(r"\*>[^\n]*", "", text)
    else:
        code = "\n".join(x[7:72] for x in text.split("\n") if x[6:7] not in ("*", "/"))
    return [m[1] + " ;" for m in EXEC_SQL.finditer(code)]


# -- stores a client call names ---------------------------------------------------------------------------------------

_LIT = r"""["'`](?P<n>[A-Za-z][\w.-]*)"""
_WHOLE = _LIT + r"""["'`]"""
_MONGO_PY = "insert_one|insert_many|update_one|update_many|delete_one|delete_many|replace_one|bulk_write"
_MONGO_JS = "insertOne|insertMany|updateOne|updateMany|deleteOne|deleteMany|replaceOne|bulkWrite"
CALLS = tuple(
    (kind, frozenset(deps), exts, re.compile(pattern, re.DOTALL))
    for kind, deps, exts, pattern in (
        (
            "keyspace",
            [("pypi", "redis"), ("npm", "redis"), ("npm", "ioredis"), ("rubygems", "redis")],
            ("py", "rb", *_JS),
            r"(?i)\b\w*(?:redis|rdb|cache|kv)\w*\.(?:(?P<w>set|setex|setnx|hset|hmset|hdel|del|delete|incr|incrby|decr"
            r"|lpush|rpush|sadd|srem|zadd|zrem|expire|xadd)|get|mget|hget|hgetall|lrange|smembers|zrange|exists|ttl"
            r"|xread)\(\s*f?" + r"""["'`](?P<n>[A-Za-z][\w-]*)""",
        ),
        (
            "bucket",
            [("pypi", "boto3")],
            ("py",),
            r"\.(?:(?P<w>put_object|delete_objects?|copy_object|upload_file|upload_fileobj|create_multipart_upload)"
            r"|get_object|head_object|download_file|download_fileobj|list_objects(?:_v2)?)"
            r"\([^()]{0,300}?\bBucket\s*=\s*" + _WHOLE,
        ),
        (
            "bucket",
            [("npm", "aws-sdk"), ("npm", "minio")],
            _JS,
            r"\.(?:(?P<w>putObject|deleteObjects?|copyObject|upload)|getObject|headObject|listObjects(?:V2)?)"
            r"\(\s*\{[^{}]{0,300}?\bBucket\s*:\s*" + _WHOLE,
        ),
        (
            "bucket",
            [("pypi", "google-cloud-storage")],
            ("py",),
            r"\.bucket\(\s*" + _WHOLE + r"\s*\)(?P<w>[^;\n]{0,200}?\.(?:upload_from_\w+|delete|rewrite|compose)\()?",
        ),
        (
            "queue",
            [("pypi", "kafka-python"), ("pypi", "confluent-kafka"), ("pypi", "aiokafka")],
            ("py",),
            r"\b\w*(?:produc|kafka)\w*\.(?P<w>send|produce|send_and_wait)\(\s*" + _WHOLE,
        ),
        (
            "queue",
            [("pypi", "kafka-python"), ("pypi", "confluent-kafka"), ("pypi", "aiokafka")],
            ("py",),
            r"\b(?:AIO)?KafkaConsumer\(\s*" + _WHOLE + r"|\.subscribe\(\s*\[\s*" + _WHOLE.replace("<n>", "<n2>"),
        ),
        (
            "queue",
            [("npm", "kafkajs")],
            _JS,
            r"\.(?:(?P<w>send)|subscribe)\(\s*\{[^{}]{0,200}?\btopic\s*:\s*" + _WHOLE,
        ),
        ("queue", [("npm", "bullmq"), ("npm", "bull")], _JS, r"\bnew\s+(?:(?P<w>Queue)|Worker)\(\s*" + _WHOLE),
        (
            "queue",
            [("pypi", "pika")],
            ("py",),
            r"\.basic_(?:(?P<w>publish)|consume)\([^()]{0,300}?\b(?:routing_key|queue)\s*=\s*" + _WHOLE,
        ),
        (
            "collection",
            [("pypi", "pymongo"), ("pypi", "motor"), ("pypi", "firebase-admin"), ("pypi", "google-cloud-firestore")],
            ("py",),
            r"\.(?:collection|get_collection)\(\s*" + _WHOLE + r"\s*\)"
            rf"(?P<w>[^;\n]{{0,200}}?\.(?:{_MONGO_PY}|find_one_and_\w+|add|set|update|delete)\()?",
        ),
        (
            "collection",
            [("npm", "mongodb"), ("npm", "mongoose"), ("npm", "firebase-admin")],
            _JS,
            r"\.collection\(\s*" + _WHOLE + r"\s*\)"
            rf"(?P<w>[^;\n]{{0,200}}?\.(?:{_MONGO_JS}|findOneAnd\w+|add|set|update|delete)\()?",
        ),
    )
)
"""A store a client call names by a string literal: its kind, the public dependencies (ecosystem, name) one of which
the lockfiles must name, the extensions read, and the call. Group `n` is the store; where group `w` matched the call
writes it, otherwise it reads it. A scoped npm package and a Go module are never named in a profile, so no call of
theirs is read."""

# -- per-file counts and flags, by language ---------------------------------------------------------------------------

_LOCKS = r"(?:[Mm]utex|MUTEX|mtx|rwlock|[Ss]pin_?lock|[Ss]emaphore|condvar)\w*\(|atomic_\w+\("
SYNC = {
    k: re.compile(v)
    for exts, v in (
        (
            ("go",),
            (
                r"\bsync\.(?:RWMutex|Mutex|Once|WaitGroup|Cond|Map|Pool)\b|\.R?Lock\(\)|\.R?Unlock\(\)|\batomic\.\w+"
                r"|\bgo\s+(?:func\b|[A-Za-z_][\w.]*\()|\bmake\(chan\b|\bselect\s*\{|\berrgroup\.\w+"
            ),
        ),
        (
            _CPP,
            _LOCKS + r"|\bstd::(?:mutex|shared_mutex|recursive_mutex|lock_guard|unique_lock|shared_lock"
            r"|scoped_lock|atomic|thread|jthread|async|condition_variable|future|promise)\b|\bpthread_\w+\("
            r"|\b_Atomic\b|\b__sync_\w+|(?:thread|thr)_create\w*\(|\bCreateThread\("
            r"|\b(?:Enter|Leave)CriticalSection\(|\bInterlocked\w+\(|(?:cond|cv)_(?:wait|signal|broadcast|wake)\w*\(",
        ),
        (
            ("rs",),
            (
                r"\b(?:Mutex|RwLock|Condvar|Barrier|Once|OnceLock)::new\b|\.lock\(\)|\.(?:read|write)\(\)\.(?:unwrap|await)"
                r"|\bAtomic(?:Bool|Usize|Isize|U8|U16|U32|U64|I8|I16|I32|I64|Ptr)\b|\bcompare_exchange\w*"
                r"|\b(?:thread|tokio|task)::spawn\b|\brayon::|\bpar_iter\b|\bmpsc::\w*channel\b|\bcrossbeam\w*::"
            ),
        ),
        (
            ("py",),
            (
                r"\bthreading\.(?:R?Lock|Semaphore|Condition|Event|Thread|Barrier)\b|\bmultiprocessing\.\w+"
                r"|\basyncio\.(?:Lock|Semaphore|Event|Queue|create_task|gather)\b|\b(?:Thread|Process)PoolExecutor\b"
            ),
        ),
        (
            _JVM,
            (
                r"\bsynchronized\b|\bReentrant(?:ReadWrite)?Lock\b|\bAtomic(?:Integer|Long|Boolean|Reference)\w*\b"
                r"|\bnew\s+Thread\(|\bExecutorService\b|\bCompletableFuture\b|\bCountDownLatch\b|\bSemaphore\b|\bvolatile\b"
                r"|\bMutex\(\)|\.withLock\b|\b(?:launch|async)\s*[({]"
            ),
        ),
        (
            ("cs",),
            r"\block\s*\(|\bInterlocked\.\w+|\bSemaphoreSlim\b|\bMonitor\.(?:Enter|Exit)\(|\bnew\s+Thread\(|\bTask\.Run\(",
        ),
        (_JS, r"\bAtomics\.\w+|\bnew\s+(?:Shared)?Worker\(|\bSharedArrayBuffer\b"),
        (("rb",), r"\b(?:Mutex|Thread|Queue|ConditionVariable)\.new\b|\.synchronize\b|\bConcurrent::\w+"),
        (("swift",), r"\bNSLock\b|\bDispatch(?:Queue|Semaphore|Group)\b|\bos_unfair_lock\w*|\bTask\s*\{|\bactor\s+\w"),
    )
    for k in exts
}
"""Call sites of concurrency primitives: locks and mutexes, atomics, and spawning a thread, a task or a channel."""
FFI = {
    k: re.compile(v, re.MULTILINE)
    for exts, v in (
        (("go",), r'^import\s+"C"[ \t]*$|^[ \t]+"C"[ \t]*$'),
        (_CPP, r'\bextern\s+"C"|\bJNIEXPORT\b|\bJNIEnv\b|\bnapi_\w+\(|\bNapi::|\bnode_api\.h\b'),
        (("rs",), r'\bextern\s+"C"|#\[(?:unsafe\()?no_mangle|#\[wasm_bindgen|#\[napi'),
        (
            _JVM,
            (
                r"\bSystem\.loadLibrary\(|^[ \t]*(?:(?:public|private|protected|static|final)[ \t]+)*native[ \t]+\w"
                r"|\bexternal\s+fun\b"
            ),
        ),
        (("py",), r"^[ \t]*(?:import|from)\s+(?:ctypes|cffi)\b"),
        (_JS, r"\bWebAssembly\.instantiate\w*\(|\bfrom\s+['\"][^'\"]+\.node['\"]|\brequire\(['\"][^'\"]+\.node['\"]\)"),
        (("cs",), r"\[DllImport\("),
    )
    for k in exts
}
"""A boundary to another language, as the language itself declares it: cgo, `extern "C"`, JNI, N-API, wasm-bindgen."""
CYTHON = re.compile(r"\.p(yx|xd)\Z")  # a Cython file is the boundary itself
BENCH_PATH = re.compile(r"(^|/)(benches|benchmarks)/")
BENCH = {
    k: re.compile(v, re.MULTILINE)
    for exts, v in (
        (("go",), r"^func Benchmark\w*\("),
        (("rs",), r"\bcriterion_(?:group|main)!|#\[bench\]"),
        (_CPP, r"^[ \t]*BENCHMARK(?:_\w+)?\(|\bbenchmark::State\b"),
        (_JVM, r"^[ \t]*@Benchmark\b"),
        (("py",), r"\bpytest\.mark\.benchmark\b|^[ \t]*def\s+test_\w+\([^)]*\bbenchmark\b"),
        (_JS, r"\bnew\s+Benchmark(?:\.Suite)?\(|^[ \t]*bench\(\s*['\"`]"),
        (("cs",), r"^[ \t]*\[Benchmark\b"),
    )
    for k in exts
}
"""A benchmark as the language's own tooling finds it, or a file in a `benches/` or `benchmarks/` folder. A file's
name says nothing."""
CLIENTS = {
    k: [(re.compile(gate, re.MULTILINE), re.compile(made, re.DOTALL)) for gate, made in rows]
    for exts, rows in (
        (
            ("go",),
            (
                (r'"github\.com/aws/aws-sdk-go(?:-v2)?/service/', r"\b\w+\.(?:NewFromConfig|New)\("),
                (r'"cloud\.google\.com/go/', r"\b(?:storage|firestore|pubsub|bigquery|spanner|datastore)\.NewClient\("),
                (r'"github\.com/(?:redis/go-redis|go-redis/redis)', r"\bredis\.New\w*Client\("),
                (r'"github\.com/(?:segmentio/kafka-go|IBM/sarama|Shopify/sarama)"', r"\b(?:kafka|sarama)\.New\w+\("),
                (r'"github\.com/nats-io/nats\.go"', r"\bnats\.Connect\("),
                (r'"go\.mongodb\.org/mongo-driver', r"\bmongo\.(?:Connect|NewClient)\("),
                (r'"google\.golang\.org/grpc"', r"\bgrpc\.(?:NewClient|Dial|DialContext)\("),
                (r'"(?:github\.com/go-resty/resty|resty\.dev)/v\d"', r"\bresty\.New\("),
            ),
        ),
        (
            ("py",),
            (
                (r"^[ \t]*(?:import|from)\s+boto3\b", r"\bboto3\.(?:client|resource)\("),
                (r"^[ \t]*(?:import|from)\s+redis\b", r"\b(?:redis\.)?(?:Strict)?Redis(?:\.from_url)?\("),
                (r"^[ \t]*(?:import|from)\s+(?:pymongo|motor)\b", r"\b(?:Async(?:IOMotor)?)?MongoClient\("),
                (
                    r"^[ \t]*(?:import|from)\s+(?:kafka|confluent_kafka|aiokafka)\b",
                    r"\b(?:AIO)?Kafka\w+\(|\bProducer\(",
                ),
                (r"^[ \t]*(?:import|from)\s+google\.cloud\b", r"\b\w+\.Client\("),
                (r"^[ \t]*(?:import|from)\s+grpc\b", r"\bgrpc\.(?:aio\.)?(?:insecure|secure)_channel\("),
                (r"^[ \t]*(?:import|from)\s+(?:openai|anthropic|stripe)\b", r"\b(?:Async)?(?:OpenAI|Anthropic)\("),
                (r"^[ \t]*(?:import|from)\s+httpx\b", r"\bhttpx\.(?:Async)?Client\([^()]*\bbase_url\s*="),
            ),
        ),
        (
            _JS,
            (
                (r"""['"]@aws-sdk/client-""", r"\bnew\s+\w+Client\("),
                (r"""['"]aws-sdk['"]""", r"\bnew\s+AWS\.\w+\("),
                (r"""['"](?:io)?redis['"]""", r"\bnew\s+Redis(?:\.Cluster)?\(|\bcreateClient\("),
                (r"""['"]mongodb['"]""", r"\bnew\s+MongoClient\("),
                (r"""['"]kafkajs['"]""", r"\bnew\s+Kafka\("),
                (r"""['"]@google-cloud/""", r"\bnew\s+(?:Storage|Firestore|PubSub|BigQuery|Datastore)\("),
                (r"""['"](?:openai|@anthropic-ai/sdk|stripe)['"]""", r"\bnew\s+(?:OpenAI|Anthropic|Stripe)\("),
                (r"""['"]axios['"]""", r"\baxios\.create\(\s*\{[^{}]*\bbaseURL\s*:"),
            ),
        ),
        (
            _JVM,
            (
                (r"\bsoftware\.amazon\.awssdk\.", r"\b\w+Client\.(?:builder|create)\(\)"),
                (r"\bretrofit2\.", r"\bRetrofit\.Builder\(\)"),
                (r"\borg\.springframework\.web\.", r"\b(?:WebClient|RestClient)\.builder\(\)[^;]*\.baseUrl\("),
                (r"\bio\.grpc\.", r"\bManagedChannelBuilder\.for(?:Address|Target)\("),
            ),
        ),
        (
            ("rs",),
            (
                (r"\baws_sdk_\w+", r"\baws_sdk_\w+::Client::new\(|\bClient::(?:new|from_conf)\("),
                (r"\bredis::", r"\bredis::Client::open\("),
                (r"\btonic::", r"\b\w+Client::connect\("),
                (r"\breqwest::", r"\breqwest::Client::builder\(\)[^;]*\.base_url\("),
            ),
        ),
    )
    for k in exts
}
"""Constructions of an outbound service client: the file imports a public SDK (the gate) and constructs its client, or
constructs an HTTP client with a base URL."""


class Graph:
    """What one tip's files say of stores, read file by file (`read`); `stores` is the table sent."""

    def __init__(self) -> None:
        self.declared: list[tuple[str, list[tuple[str, str]]]] = []  # each declaring file's DDL, replayed in path order
        self.wrote: dict[str, set[str]] = collections.defaultdict(set)  # table -> files
        self.read_: dict[str, set[tuple[str, bool]]] = collections.defaultdict(set)  # table -> (file, it also writes)
        self.queries: dict[str, tuple[set[str], set[str]]] = {}  # a named query's tables
        self.defined: set[str] = set()  # the methods generated code defines
        self.callers: dict[str, set[str]] = collections.defaultdict(set)  # file -> the named queries it calls
        self.called: list[tuple[int, str, str, bool]] = []  # CALLS row, store, file, whether it wrote

    @staticmethod
    def first(paths: list[str]) -> bool:
        """Whether a blob is read before the source files: a `.sql` file, for the queries it names."""
        return any(p.lower().endswith(".sql") for p in paths)

    def read(self, path: str, body: bytes, row: dict[str, Any]) -> dict[str, Any]:
        """One tip file's counts and flags for its row, each only where its language has a table for it; what the file
        says of stores is kept."""
        ext, kind = row["ext"], row["kind"]
        if row.get("binary", True):
            return {}
        if CYTHON.search(path) and kind != "vendored":
            return {"ffi": True}
        generated = kind == "generated" or row.get("generated_header")
        if generated and ext == "go" and self.queries:
            self.defined.update(QUERY_METHOD.findall(body.decode("latin-1")))
        if path.lower().endswith(".ddl") and kind != "test" and not ASIDE.search(path):
            self.declared.append((path, ddl(body.decode("latin-1"))))
        if kind not in ("source", "test") or generated or ext not in ("sql", *COBOL, *FAMILY):
            return {}
        text = body.decode("latin-1")
        bench = bool(BENCH_PATH.search(path)) or bool((rx := BENCH.get(ext)) and rx.search(text))
        if kind == "test":
            return {"bench": bench}
        if ext == "sql":
            return {"bench": bench, "migration": self._sql(path, text)}
        if ext in COBOL:  # its locks are CICS's and the file control's: none is counted
            for sql in embedded(text) if not ASIDE.search(path) else ():
                self._refs(path, sql)
            return {"bench": bench, "migration": False, "sync_refs": 0}
        code = functools.cache(lambda: strip(text, FAMILY[ext]))

        def count(rx: re.Pattern[str]) -> int:
            return len(rx.findall(code()[0])) if rx.search(text) else 0

        migration = bool(MIGRATIONS.search(path) and MIGRATES.search(text))
        if QUOTED_SQL.search(text) and not ASIDE.search(path):
            for sql in statements(*code()):
                changes = ddl(sql)
                if changes:
                    self.declared.append((path, changes))
                if not migration:
                    self._refs(path, sql)
        if ext == "go" and self.queries and not ASIDE.search(path):
            self.callers[path].update(self._calls.findall(code()[0]))
        for i, (_kind, _deps, exts, rx) in enumerate(CALLS):
            if ext in exts and rx.search(text) and not ASIDE.search(path):
                for m in rx.finditer(code()[0]):
                    name = m["n"] or m.groupdict().get("n2")
                    self.called.append((i, name.lower(), path, bool(m.groupdict().get("w"))))
        row: dict[str, Any] = {"bench": bench, "migration": migration}
        if ext in FFI:
            row["ffi"] = bool(count(FFI[ext]))
        if ext in SYNC:
            row["sync_refs"] = count(SYNC[ext])
        if ext in CLIENTS:
            row["client_refs"] = sum(count(made) for gate, made in CLIENTS[ext] if gate.search(text))
        return row  # a field whose language has no table is not sent: not measured, never 0

    def _sql(self, path: str, text: str) -> bool:
        """A `.sql` file: a migration (its up half declares), named queries, or statements; whether a migration."""
        migration = bool(MIGRATIONS.search(path))
        if ASIDE.search(path):
            return migration
        marks = list(QUERY.finditer(text))
        for m, nxt in zip(marks, [*marks[1:], None]):
            self.queries[m[1]] = self._refs(path, text[m.end() : nxt.start() if nxt else len(text)])
        if marks:
            return False
        if not (migration and DOWN.search(path.rsplit("/", 1)[-1])):
            up = DOWN_HALF.split(text)[0] if migration else text
            self.declared.append((path, ddl(up, drops=migration)))
            if not migration:
                self._refs(path, up)
        return migration

    def _refs(self, path: str, sql: str) -> tuple[set[str], set[str]]:
        wrote, read = tables(sql)
        for t in wrote:
            self.wrote[t].add(path)
        for t in read:
            self.read_[t].add((path, bool(wrote)))
        return wrote, read

    @functools.cached_property
    def _calls(self) -> re.Pattern[str]:
        return re.compile(r"\.(" + "|".join(sorted(self.queries, key=len, reverse=True)) + r")\(")

    def stores(self, ids: dict[str, int], deps: list[dict[str, str]]) -> list[dict[str, Any]]:
        """Every store, by an index, with the ids of the files that write and read it. A table is one declared or
        written; a read counts for a declared table, or, where the repository declares none, in a statement that also
        writes."""
        for path, names in self.callers.items():
            for name in names & self.defined:
                wrote, read = self.queries[name]
                for t in wrote:
                    self.wrote[t].add(path)
                for t in read:
                    self.read_[t].add((path, bool(wrote)))
        declared: set[str] = set()
        for _path, changes in sorted(self.declared):
            for sign, name in changes:
                (declared.add if sign == "+" else declared.discard)(name)
        found: dict[tuple[str, str], tuple[set[str], set[str], bool]] = {}
        readers = {
            t: {p for p, wrote in files if t in declared or (not declared and wrote)} for t, files in self.read_.items()
        }
        for t in declared | set(self.wrote) | ({t for t, files in readers.items() if files} if not declared else set()):
            found["table", t] = (self.wrote.get(t, set()), readers.get(t, set()), t in declared)
        named = {(d["eco"], d["name"]) for d in deps}
        for i, name, path, wrote in self.called:
            kind, need, _exts, _rx = CALLS[i]
            if need & named:
                found.setdefault((kind, name), (set(), set(), False))[not wrote].add(path)

        def files(paths: set[str]) -> list[int]:
            return sorted(ids[p] for p in paths)[:MAX_FILES]

        rows = sorted(
            (
                {"kind": kind, "writers": files(w), "readers": files(r), "declared": d}
                for (kind, _), (w, r, d) in found.items()
            ),
            key=lambda row: (row["kind"], row["writers"], row["readers"], row["declared"]),
        )  # ordered by what is sent, never by name
        return [{"store": i, **row} for i, row in enumerate(rows[:MAX_STORES], 1)]
