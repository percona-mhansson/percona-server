#!/usr/bin/env python3
"""Golden corpus for the parser-extraction work.

Phase 0, step 2 of libmysqlparser-project/plan.md.

The corpus is a set of SQL statements. For every statement the golden file
records what the current server parser does with it:

  * the token stream (token name and byte span of every token, from a
    lexer-only pass over the statement),
  * the normalized digest text and the digest hash,
  * the error code, SQLSTATE and message (the message carries the position,
    "... near '...' at line N"), and any warnings raised while parsing.

Every later phase must reproduce the golden file exactly; `compare` reports
any difference.

Subcommands:

  extract   Collect statements from mysql-test: .test and .inc files (read
            the way mysqltest reads them) and .result files (the echoed
            statements, which include `eval` statements with variables
            already substituted). Writes corpus JSONL.
  fuzz      Derive a deterministic fuzz corpus from a corpus (truncations,
            token deletions/duplications/swaps, injected comments, quotes and
            keywords). Same input and seed always give the same output.
  record    Feed a corpus to the parser_golden-t gunit binary and write the
            golden JSONL. Statements that crash the binary are recorded as
            such and the run continues after them.
  compare   Diff two golden files keyed on statement id. The numbers in
            build-dependent messages (the stack bytes in use reported by a
            stack overrun) are ignored unless --exact is given.
  stats     Summarize a corpus or golden file.

Typical use (build the recorder with `ninja parser_golden-t`):

  P=libmysqlparser-project/scripts/parser_golden_corpus.py
  B=build/debug/runtime_output_directory/parser_golden-t
  $P extract -o corpus/mtr.jsonl
  $P fuzz corpus/mtr.jsonl -o corpus/fuzz.jsonl
  $P record --binary $B corpus/mtr.jsonl corpus/fuzz.jsonl \\
      -o corpus/golden-default.jsonl
  $P record --binary $B corpus/mtr.jsonl corpus/fuzz.jsonl \\
      --sql-mode DEFAULT,ANSI_QUOTES,PIPES_AS_CONCAT,NO_BACKSLASH_ESCAPES,\\
IGNORE_SPACE,HIGH_NOT_PRECEDENCE -o corpus/golden-lexmodes.jsonl
  ... later, after changing the parser, record again into new files ...
  $P compare corpus/golden-default.jsonl new-default.jsonl \\
      --corpus corpus/mtr.jsonl --corpus corpus/fuzz.jsonl

Keep the corpus files that a golden file was recorded from: extracting again
from a newer mysql-test gives a different corpus.

The recorder runs the server parser in the gunit environment, not in mysqld.
What it records therefore includes some artifacts of that environment, which
are stable but differ from a running server:
  * no storage engine plugins: ENGINE=<name> fails with ER_UNKNOWN_STORAGE_
    ENGINE (1286), and without NO_ENGINE_SUBSTITUTION the recorder crashes;
  * EXPLAIN ... FOR SCHEMA crashes (changing the current database needs
    locking that the unit test setup does not initialize);
  * the current database is "test", lower_case_table_names is 0, and the
    session character set is the server default.
Crashes are recorded with status "crash" and do not stop the run.

File formats (one JSON object per line, sorted keys):

  corpus:  {"id", "sql", "origin": "mtr"|"fuzz", "src": "path:line",
            "nsrc": occurrences, "expect": [mysqltest --error values]}
  golden:  {"id", "status": "ok"|"error"|"crash", "tokens": [[name, start,
            end], ...], "digest_text", "digest", "errno", "sqlstate",
            "message", "warnings": [[code, message], ...]}

SQL text that is not valid UTF-8 is kept byte-exact: it is decoded with
surrogateescape and written with JSON \\udcXX escapes.

Only the standard library is used.
"""

import argparse
import collections
import hashlib
import json
import os
import random
import re
import subprocess
import sys

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def to_text(b):
    return b.decode("utf-8", "surrogateescape")


def to_bytes(s):
    return s.encode("utf-8", "surrogateescape")


def stmt_id(sql_bytes):
    return hashlib.sha1(sql_bytes).hexdigest()[:16]


def write_jsonl(path, records):
    out = sys.stdout if path == "-" else open(path, "w", encoding="ascii")
    try:
        for r in records:
            out.write(json.dumps(r, sort_keys=True, ensure_ascii=True))
            out.write("\n")
    finally:
        if out is not sys.stdout:
            out.close()


def read_jsonl(path):
    with open(path, encoding="ascii") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


# ---------------------------------------------------------------------------
# mysqltest reader
#
# A port of read_line() and the command dispatch from client/mysqltest.cc,
# reduced to what is needed to find the SQL statements a test sends.
# ---------------------------------------------------------------------------

MYSQLTEST_COMMANDS = set(
    """connection query connect sleep inc dec source disconnect let echo expr
    while end save_master_pos sync_with_master sync_slave_with_master error
    send reap dirty_close replace_result replace_column ping eval
    enable_query_log disable_query_log enable_result_log disable_result_log
    enable_connect_log disable_connect_log wait_for_slave_to_stop
    enable_warnings disable_warnings enable_info disable_info
    enable_session_track_info disable_session_track_info enable_metadata
    disable_metadata enable_async_client disable_async_client exec execw
    exec_in_background delimiter disable_abort_on_error enable_abort_on_error
    vertical_results horizontal_results query_vertical query_horizontal
    sorted_result partially_sorted_result lowercase_result skip_if_hypergraph
    start_timer end_timer character_set disable_ps_protocol enable_ps_protocol
    if disable_testcase enable_testcase replace_regex replace_numeric_round
    remove_file file_exists write_file copy_file perl die assert exit skip
    chmod append_file cat_file diff_files send_quit change_user mkdir rmdir
    list_files list_files_write_file list_files_append_file send_shutdown
    shutdown_server result_format move_file remove_files_wildcard
    copy_files_wildcard send_eval output reset_connection query_attributes
    select_db""".split()
)

# Commands whose argument is SQL sent to the server.
SQL_COMMANDS = {"query", "send", "query_vertical", "query_horizontal"}
# Same, but the argument is subject to $variable substitution first.
EVAL_COMMANDS = {"eval", "send_eval"}
# Commands followed by a here-document that ends at a terminator line.
HEREDOC_COMMANDS = {"perl", "write_file", "append_file"}

SPACE = b" \t\n\r\f\v"


class TestReader:
    """Reads "lines" (commands) from a test file like mysqltest does."""

    def __init__(self, data):
        self.d = data.replace(b"\r\n", b"\n")
        self.i = 0
        self.lineno = 1
        self.delimiter = b";"

    def eof(self):
        return self.i >= len(self.d)

    def _getc(self):
        c = self.d[self.i : self.i + 1]
        self.i += 1
        if c == b"\n":
            self.lineno += 1
        return c

    def _peek(self, k=0):
        return self.d[self.i + k : self.i + k + 1]

    def _match_delimiter(self, c):
        """c was just read; consume the rest of the delimiter if it follows."""
        dl = self.delimiter
        if c != dl[:1]:
            return False
        if self.d[self.i : self.i + len(dl) - 1] == dl[1:]:
            for _ in range(len(dl) - 1):
                self._getc()
            return True
        return False

    def _delimiter_change(self, buf):
        """check_delimiter_change(): '$' must not start a dollar quote."""
        if self.delimiter != b";" or self._peek() != b"$":
            return True
        s = bytes(buf).rstrip(SPACE)
        if len(s) == len(buf):
            return False
        return s.lower().endswith(b"delimiter")

    def _dollar_quote(self, nxt, buf):
        if nxt != b"$":
            return False
        n2 = self._peek()
        return n2 in (b" ", b"\n", b"") and len(buf) > 0 and buf[-1:] in (
            b" ",
            b"\t",
            b"\n",
        )

    def read_line(self):
        """Returns (start_line, bytes) or None at end of file."""
        if self.eof():
            return None
        buf = bytearray()
        state = "line_start"
        last_quote = b""
        last_char = b""
        have_slash = False
        start = self.lineno
        while not self.eof():
            c = self._getc()
            skip = False
            if state == "normal":
                if self._match_delimiter(c):
                    return start, bytes(buf)
                if c == b"{" and (
                    bytes(buf[:5]).lower() == b"while"
                    or bytes(buf[:2]).lower() == b"if"
                ):
                    buf += c
                    return start, bytes(buf)
                if c in (b"'", b'"', b"`"):
                    if not have_slash:
                        last_quote = c
                        state = "quote"
                elif c == b"$" and not have_slash and not self._delimiter_change(buf):
                    nxt = self._peek()
                    if self._dollar_quote(nxt, buf):
                        buf += c
                        c = self._getc()
                        state = "dollar"
                have_slash = c == b"\\"
            elif state == "comment":
                if c == b"\n":
                    return start, bytes(buf)
            elif state == "line_start":
                if c in (b"#", b"-"):
                    state = "comment"
                elif c in SPACE and c != b"":
                    if c == b"\n":
                        if last_char == b"\n":
                            return start, b""
                        start = self.lineno
                    skip = True
                elif self._match_delimiter(c):
                    return start, bytes(buf)
                elif c == b"}":
                    buf += c
                    return start, bytes(buf)
                elif c in (b"'", b'"', b"`"):
                    last_quote = c
                    state = "quote"
                elif c == b"$" and not have_slash and not self._delimiter_change(buf):
                    nxt = self._peek()
                    if self._dollar_quote(nxt, buf):
                        buf += c
                        c = self._getc()
                        state = "dollar"
                    else:
                        state = "normal"
                else:
                    state = "normal"
            elif state == "quote":
                if c == last_quote:
                    state = "normal"
                elif c == b"\\":
                    state = "slash_in_quote"
            elif state == "slash_in_quote":
                state = "quote"
            elif state == "dollar":
                if c == b"$" and self._peek() == b"$":
                    buf += c
                    c = self._getc()
                    state = "normal"
            last_char = c
            if not skip:
                buf += c
        return start, bytes(buf)

    def skip_heredoc(self, terminator):
        """Skips lines up to and including the one that is `terminator`."""
        while not self.eof():
            j = self.d.find(b"\n", self.i)
            if j < 0:
                j = len(self.d)
            line = self.d[self.i : j]
            self.i = j + 1
            self.lineno += 1
            if line.strip() == terminator:
                return


def first_word(b):
    m = re.match(rb"\s*([A-Za-z_]+)", b)
    return m.group(1).lower().decode() if m else ""


def parse_expected_errors(arg):
    return [e for e in re.split(r"[\s,]+", to_text(arg).strip()) if e]


def extract_test_file(data):
    """Yields (lineno, sql_bytes, expected_errors) for one .test/.inc file."""
    r = TestReader(data)
    expect = []
    while True:
        got = r.read_line()
        if got is None:
            return
        lineno, line = got
        text = line.strip(SPACE)
        if not text or text == b"}":
            continue
        if text.startswith(b"#"):
            continue
        if text.startswith(b"--"):
            # "--command args" up to end of line. Plain "-- text" is a comment.
            body = text[2:]
            if not body or body[:1] in SPACE:
                continue
            cmd = first_word(body)
            arg = body[len(cmd) :].strip(SPACE)
            if cmd not in MYSQLTEST_COMMANDS:
                continue
        elif text.startswith(b"-"):
            continue
        else:
            cmd = first_word(text)
            if cmd not in MYSQLTEST_COMMANDS:
                yield lineno, text, expect
                expect = []
                continue
            arg = text[len(cmd) :].strip(SPACE)
        # A mysqltest command.
        if cmd == "error":
            expect = parse_expected_errors(arg)
        elif cmd == "delimiter":
            new = arg.split()[0] if arg.split() else b""
            if new:
                r.delimiter = new
        elif cmd in SQL_COMMANDS:
            if arg:
                yield lineno, arg, expect
            expect = []
        elif cmd in EVAL_COMMANDS:
            # Unsubstituted text is not what the server sees; the substituted
            # form is picked up from the .result file instead.
            if arg and b"$" not in arg:
                yield lineno, arg, expect
            expect = []
        elif cmd in HEREDOC_COMMANDS:
            words = arg.split()
            term = b"EOF"
            if cmd == "perl" and words:
                term = words[0]
            elif cmd != "perl" and len(words) >= 2:
                term = words[1]
            r.skip_heredoc(term)


# Words that can start a statement; used to recognize echoed statements in
# .result files, where they are mixed with query output.
STATEMENT_START = set(
    """alter analyze begin binlog cache call change check checksum clone commit
    create deallocate delete describe desc do drop execute explain flush get
    grant handler help import insert install kill load lock optimize prepare
    purge rename repair replace reset resignal restart revoke rollback
    savepoint select set show shutdown signal start stop table truncate
    uninstall unlock update use values with xa""".split()
)
RESULT_DELIMITERS = (b";", b"|", b"$$", b"//", b"||")


def extract_result_file(data):
    """Yields (lineno, sql_bytes) for statements echoed in a .result file.

    Echoed statements start at column 0 with a statement keyword and end with
    the delimiter that was active, which the .result file does not record;
    the usual delimiters are tried. Output rows are tab separated, so lines
    with tabs are never statement starts. This is a heuristic: a stray output
    row that looks like a statement only adds a harmless entry to the corpus.
    """
    lines = data.replace(b"\r\n", b"\n").split(b"\n")
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if (
            b"\t" not in line
            and line[:1].isalpha()
            and first_word(line) in STATEMENT_START
        ):
            start = i
            stmt = []
            while i < n and len(stmt) < 2000:
                stmt.append(lines[i])
                end = lines[i].rstrip(SPACE)
                hit = next((d for d in RESULT_DELIMITERS if end.endswith(d)), None)
                if hit:
                    text = b"\n".join(stmt).rstrip(SPACE)[: -len(hit)].strip(SPACE)
                    if text:
                        yield start + 1, text
                    break
                if lines[i].startswith(b"ERROR ") or lines[i].startswith(b"Warning"):
                    break
                i += 1
        i += 1


def iter_mtr_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for f in sorted(filenames):
            if f.endswith((".test", ".inc", ".result")):
                yield os.path.join(dirpath, f)


def cmd_extract(args):
    root = args.mysql_test
    entries = collections.OrderedDict()  # sql bytes -> record
    counts = collections.Counter()

    def add(sql, src, expect, kind):
        if len(sql) > args.max_bytes:
            counts["skipped_too_long"] += 1
            return
        if b"\x00" in sql:
            counts["skipped_nul"] += 1
            return
        e = entries.get(sql)
        if e is None:
            entries[sql] = {
                "id": stmt_id(sql),
                "sql": to_text(sql),
                "origin": "mtr",
                "src": src,
                "nsrc": 1,
                "expect": expect,
            }
            counts["unique_" + kind] += 1
        else:
            e["nsrc"] += 1
        counts["all_" + kind] += 1

    # .test/.inc first so that a statement's src points at the test source
    # when it exists there; .result files only add what is missing.
    files = list(iter_mtr_files(root))
    for kind in ("test", "result"):
        for path in files:
            is_result = path.endswith(".result")
            if is_result != (kind == "result"):
                continue
            rel = os.path.relpath(path, os.path.dirname(os.path.abspath(root)))
            with open(path, "rb") as f:
                data = f.read()
            counts["files_" + kind] += 1
            if is_result:
                for lineno, sql in extract_result_file(data):
                    add(sql, f"{rel}:{lineno}", [], kind)
            else:
                for lineno, sql, expect in extract_test_file(data):
                    add(sql, f"{rel}:{lineno}", list(expect), kind)

    write_jsonl(args.output, entries.values())
    for k in sorted(counts):
        print(f"{k:24} {counts[k]}", file=sys.stderr)
    print(f"{'corpus_size':24} {len(entries)}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Fuzzing
# ---------------------------------------------------------------------------

TOKEN_RE = re.compile(
    rb"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`[^`]*`|/\*.*?\*/|--[^\n]*|#[^\n]*"
    rb"|\w+|\s+|.",
    re.S,
)

INSERTS = [
    b"(", b")", b",", b";", b"'", b'"', b"`", b"/*", b"*/", b"/*!80000 ",
    b"/*!99999 ", b"/*+ ", b"--", b"#", b"\\", b"@", b"@@", b"?", b":=",
    b"->", b"->>", b"||", b"&&", b"!", b"_utf8mb4", b"N", b"X'", b"0x",
    b"0b", b"1e", b".", b"$$", b"\n", b"\xc3", b"\xff", b"SELECT", b"FROM",
    b"WHERE", b"NULL", b"NOT", b"IS", b"WITH", b"ROLLUP", b"AS", b"JOIN",
    b"ON", b"UNION", b"INTERVAL", b"DEFAULT", b"BINARY", b"COLLATE", b"END",
    b"BEGIN", b"IF", b"VALUES", b"ROW", b"OVER", b"WINDOW", b"LATERAL",
    b"JSON_TABLE", b"KEY", b"SET", b"VECTOR", b"1", b"-1", b"1.5", b"''",
]


def mutate(rng, sql):
    toks = TOKEN_RE.findall(sql)
    words = [i for i, t in enumerate(toks) if not t.isspace()]
    op = rng.randrange(9)
    if op == 0 or not words:  # truncate
        return sql[: rng.randrange(len(sql) + 1)], "truncate"
    if op == 1:  # delete a token
        del toks[rng.choice(words)]
        return b"".join(toks), "delete"
    if op == 2:  # duplicate a token
        i = rng.choice(words)
        toks.insert(i, toks[i] + b" ")
        return b"".join(toks), "duplicate"
    if op == 3 and len(words) > 1:  # swap adjacent tokens
        k = rng.randrange(len(words) - 1)
        a, b = words[k], words[k + 1]
        toks[a], toks[b] = toks[b], toks[a]
        return b"".join(toks), "swap"
    if op == 4:  # insert something
        i = rng.randrange(len(toks) + 1)
        toks.insert(i, b" " + rng.choice(INSERTS) + b" ")
        return b"".join(toks), "insert"
    if op == 5:  # replace a token
        toks[rng.choice(words)] = rng.choice(INSERTS)
        return b"".join(toks), "replace"
    if op == 6:  # change case
        i = rng.choice(words)
        toks[i] = toks[i].swapcase()
        return b"".join(toks), "case"
    if op == 7:  # remove all whitespace between two tokens
        spaces = [i for i, t in enumerate(toks) if t.isspace()]
        if spaces:
            del toks[rng.choice(spaces)]
        return b"".join(toks), "squeeze"
    # wrap a suffix in a versioned comment
    i = rng.choice(words)
    return (
        b"".join(toks[:i]) + b"/*!" + rng.choice([b"50000", b"80000", b"90000",
                                                  b"99999", b""])
        + b" " + b"".join(toks[i:]) + b" */",
        "version_comment",
    )


def cmd_fuzz(args):
    base = [to_bytes(r["sql"]) for r in read_jsonl(args.corpus)]
    base = [s for s in base if s.strip()]
    rng = random.Random(args.seed)
    seen = set(base)
    out = []
    ops = collections.Counter()
    attempts = 0
    while len(out) < args.count and attempts < args.count * 10:
        attempts += 1
        sql = rng.choice(base)
        for _ in range(rng.choice((1, 1, 1, 2, 3))):
            sql, op = mutate(rng, sql)
        sql = sql.strip(SPACE)
        if not sql or sql in seen or len(sql) > args.max_bytes or b"\x00" in sql:
            continue
        seen.add(sql)
        ops[op] += 1
        out.append(
            {
                "id": stmt_id(sql),
                "sql": to_text(sql),
                "origin": "fuzz",
                "src": f"seed={args.seed}#{len(out)}",
                "nsrc": 1,
                "expect": [],
            }
        )
    write_jsonl(args.output, out)
    for k in sorted(ops):
        print(f"{k:24} {ops[k]}", file=sys.stderr)
    print(f"{'fuzz_size':24} {len(out)}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Recording
#
# Protocol with parser_golden-t (see unittest/gunit/parser_golden-t.cc):
#   stdin:  for each statement "<byte length>\n<bytes>\n"
#   stdout: for each statement one line "@golden\t" followed by tab separated
#           fields, with \\ \t \n \r escaped:
#             index status tokens digest_text digest errno sqlstate message
#             warnings
#           tokens:   space separated NAME@start,end (spaces in NAME are _)
#           warnings: entries "code message" separated by \x1e
# ---------------------------------------------------------------------------

UNESC = {b"\\": b"\\", b"t": b"\t", b"n": b"\n", b"r": b"\r"}


def unescape(b):
    return re.sub(rb"\\(.)", lambda m: UNESC.get(m.group(1), m.group(1)), b)


def parse_record_line(line):
    f = line.rstrip(b"\n").split(b"\t")
    if len(f) != 10 or f[0] != b"@golden":
        raise ValueError(f"bad recorder line: {line[:200]!r}")
    _, idx, status, toks, dtext, dhash, errno, sqlstate, msg, warns = f
    tokens = []
    for t in toks.split(b" ") if toks else []:
        name, _, span = t.rpartition(b"@")
        a, _, b = span.partition(b",")
        tokens.append([to_text(name), int(a), int(b)])
    warnings = []
    for w in unescape(warns).split(b"\x1e") if warns else []:
        code, _, m = w.partition(b" ")
        warnings.append([int(code), to_text(m)])
    rec = {
        "status": to_text(status),
        "tokens": tokens,
        "digest_text": to_text(unescape(dtext)),
        "digest": to_text(dhash),
        "errno": int(errno),
        "sqlstate": to_text(sqlstate),
        "message": to_text(unescape(msg)),
        "warnings": warnings,
    }
    return int(idx), rec


def run_recorder(binary, stmts, sql_mode, timeout):
    """Runs the recorder over stmts; returns (results, complete, rc, stderr).

    results maps index to record. On a crash or timeout, results holds what
    was recorded before it and complete is False.
    """
    env = dict(os.environ)
    env["PARSER_GOLDEN"] = "1"
    env["PARSER_GOLDEN_SQL_MODE"] = sql_mode
    payload = bytearray()
    for s in stmts:
        payload += b"%d\n" % len(s) + s + b"\n"
    try:
        p = subprocess.run(
            [binary, "--gtest_filter=ParserGolden.*"],
            input=bytes(payload),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
        )
        out, rc, err = p.stdout, p.returncode, p.stderr
    except subprocess.TimeoutExpired as e:
        out, rc, err = e.stdout or b"", "timeout", e.stderr or b""
    results = {}
    for line in out.split(b"\n"):
        if line.startswith(b"@golden\t"):
            i, rec = parse_record_line(line)
            results[i] = rec
    # A failure after the last statement (e.g. on shutdown) does not matter.
    complete = len(results) == len(stmts)
    if not complete and not results and rc == 0:
        raise RuntimeError(
            "recorder produced no output; is PARSER_GOLDEN supported by "
            f"{binary}?\n{err.decode(errors='replace')[-2000:]}"
        )
    return results, complete, rc, err


def crash_record(rc, err):
    tail = err.decode(errors="replace").strip().splitlines()
    # The assertion or signal line is the most useful part of the report.
    why = [l for l in tail if "Assertion" in l or "got signal" in l][:2]
    # Drop timestamps so that records are reproducible.
    why = [re.sub(r"^\S*\d{4}-\d\d-\d\dT[\d:.]+Z( UTC)? *-? *", "", l)
           for l in why]
    return {
        "status": "crash",
        "tokens": [],
        "digest_text": "",
        "digest": "",
        "errno": 0,
        "sqlstate": "",
        "message": f"exit {rc}: " + " | ".join(why or tail[-2:]),
        "warnings": [],
    }


def record_chunk(binary, stmts, sql_mode, timeout):
    """Records one chunk, restarting the recorder after each crash.

    Returns (results, crashed indexes within the chunk).
    """
    out = [None] * len(stmts)
    crashed = []
    pos = 0
    while pos < len(stmts):
        results, complete, rc, err = run_recorder(
            binary, stmts[pos:], sql_mode, timeout
        )
        done = 0
        while done in results:
            out[pos + done] = results[done]
            done += 1
        if complete and pos + done == len(stmts):
            break
        out[pos + done] = crash_record(rc, err)
        crashed.append(pos + done)
        pos += done + 1
    return out, crashed


def cmd_record(args):
    import concurrent.futures

    corpus = []
    for path in args.corpus:
        corpus.extend(read_jsonl(path))
    if args.limit:
        corpus = corpus[: args.limit]
    stmts = [to_bytes(r["sql"]) for r in corpus]
    out = [None] * len(stmts)
    starts = list(range(0, len(stmts), args.batch))
    crashes = 0
    finished = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futures = {
            ex.submit(record_chunk, args.binary, stmts[a : a + args.batch],
                      args.sql_mode, args.timeout): a
            for a in starts
        }
        for f in concurrent.futures.as_completed(futures):
            a = futures[f]
            results, crashed = f.result()
            out[a : a + len(results)] = results
            finished += len(results)
            for c in crashed:
                crashes += 1
                print(f"crash at #{a + c} id={corpus[a + c]['id']} "
                      f"({corpus[a + c]['src']}): {results[c]['message']}",
                      file=sys.stderr)
            if not args.quiet:
                print(f"{finished}/{len(stmts)} recorded", file=sys.stderr)

    def records():
        for c, r in zip(corpus, out):
            rec = dict(r)
            rec["id"] = c["id"]
            yield rec

    write_jsonl(args.output, records())
    print(f"recorded {len(out)} statements, {crashes} crashes", file=sys.stderr)


# ---------------------------------------------------------------------------
# Comparing and statistics
# ---------------------------------------------------------------------------

FIELDS = ["status", "tokens", "digest_text", "digest", "errno", "sqlstate",
          "message", "warnings"]

# Errors whose message carries numbers that depend on the build rather than
# on what the parser does. ER_STACK_OVERRUN_NEED_MORE (1436) reports how many
# bytes of stack are in use, which changes whenever a stack frame on the
# parser's path grows or shrinks. compare ignores the numbers in these
# messages unless --exact is given.
BUILD_DEPENDENT_MESSAGES = {1436}


def comparable(rec, field, exact):
    v = rec.get(field)
    if (not exact and field == "message" and v
            and rec.get("errno") in BUILD_DEPENDENT_MESSAGES):
        return re.sub(r"\d+", "#", v)
    return v


def cmd_compare(args):
    old = {r["id"]: r for r in read_jsonl(args.old)}
    new = {r["id"]: r for r in read_jsonl(args.new)}
    sql = {}
    for path in args.corpus or []:
        for r in read_jsonl(path):
            sql[r["id"]] = r
    only_old = sorted(old.keys() - new.keys())
    only_new = sorted(new.keys() - old.keys())
    by_field = collections.Counter()
    diffs = []
    ignored = 0
    for k in old.keys() & new.keys():
        changed = [f for f in FIELDS
                   if comparable(old[k], f, args.exact)
                   != comparable(new[k], f, args.exact)]
        if changed:
            diffs.append((k, changed))
            by_field.update(changed)
        elif old[k] != new[k]:
            ignored += 1
    diffs.sort()
    shown = 0
    for k, changed in diffs:
        if shown >= args.show:
            break
        shown += 1
        print(f"=== {k} differs in {', '.join(changed)}")
        if k in sql:
            print(f"    src: {sql[k]['src']}")
            print(f"    sql: {sql[k]['sql'][:300]!r}")
        for f in changed:
            print(f"    {f}:\n      old: {json.dumps(old[k].get(f))[:500]}"
                  f"\n      new: {json.dumps(new[k].get(f))[:500]}")
    print(f"statements: old={len(old)} new={len(new)} "
          f"only_old={len(only_old)} only_new={len(only_new)} "
          f"changed={len(diffs)}")
    for f in FIELDS:
        if by_field[f]:
            print(f"  {f:12} {by_field[f]}")
    if ignored:
        print(f"ignored: {ignored} statements whose messages differ only in "
              f"build-dependent numbers (use --exact to see them)")
    return 1 if diffs or only_old or only_new else 0


def cmd_stats(args):
    for path in args.files:
        c = collections.Counter()
        errnos = collections.Counter()
        n = 0
        for r in read_jsonl(path):
            n += 1
            if "origin" in r:
                c["origin=" + r["origin"]] += 1
            if "status" in r:
                c["status=" + r["status"]] += 1
                if r["errno"]:
                    errnos[r["errno"]] += 1
                if r["warnings"]:
                    c["with_warnings"] += 1
        print(f"{path}: {n} records")
        for k in sorted(c):
            print(f"  {k:20} {c[k]}")
        if errnos:
            print("  top error codes:")
            for e, k in errnos.most_common(15):
                print(f"    {e:6} {k}")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("extract", help="collect statements from mysql-test")
    p.add_argument("--mysql-test", default="mysql-test")
    p.add_argument("--max-bytes", type=int, default=256 * 1024)
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("fuzz", help="derive a deterministic fuzz corpus")
    p.add_argument("corpus")
    p.add_argument("--seed", type=int, default=20261217)
    p.add_argument("--count", type=int, default=100000)
    p.add_argument("--max-bytes", type=int, default=64 * 1024)
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_fuzz)

    p = sub.add_parser("record", help="record golden results")
    p.add_argument("corpus", nargs="+")
    p.add_argument("--binary", required=True, help="path to parser_golden-t")
    p.add_argument("--sql-mode", default="DEFAULT",
                   help="comma separated sql_mode names; DEFAULT stands for "
                   "the server default. Keep DEFAULT (or at least "
                   "NO_ENGINE_SUBSTITUTION) in the list: without it, every "
                   "statement naming an engine crashes the recorder")
    p.add_argument("--batch", type=int, default=5000,
                   help="statements per recorder process")
    p.add_argument("--jobs", type=int, default=os.cpu_count() or 1,
                   help="recorder processes to run in parallel")
    p.add_argument("--timeout", type=int, default=1800)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--quiet", action="store_true")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_record)

    p = sub.add_parser("compare", help="diff two golden files")
    p.add_argument("old")
    p.add_argument("new")
    p.add_argument("--corpus", action="append",
                   help="corpus file(s), to show the SQL of differences")
    p.add_argument("--show", type=int, default=20)
    p.add_argument("--exact", action="store_true",
                   help="also compare the build-dependent numbers in error "
                   "messages such as the stack-overrun byte count")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("stats", help="summarize corpus or golden files")
    p.add_argument("files", nargs="+")
    p.set_defaults(func=cmd_stats)

    args = ap.parse_args()
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()
