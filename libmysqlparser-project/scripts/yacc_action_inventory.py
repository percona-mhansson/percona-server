#!/usr/bin/env python3
"""Inventory of semantic actions in a Bison grammar (sql_yacc.yy, sql_hints.yy).

Phase 0 of the parser-extraction plan: for every action in every rule
alternative, find out which server facilities the action touches, and assign
it a primary class that says how much work it is to make the action
server-independent (i.e. make it build only PT_* parse tree nodes).

Classes, from hardest to easiest (an action gets the first that applies):

  sp             builds/manipulates stored-program state (sp_head, sp_pcontext,
                 sp_instr, ...)
  runtime        reads runtime server state: system variables, sql_mode,
                 client capabilities, plugin readiness, globals
  semantic_diag  raises a non-syntax diagnostic (my_error, push_warning, ...)
  lex            reads or writes LEX / Query_block / Sql_cmd_*
  item           allocates Item_* objects directly, bypassing PTI_* nodes
  contextualize  runs ITEMIZE / CONTEXTUALIZE / make_cmd inside the grammar
  thd_other      uses THD for something not covered above
  lexer_state    touches lexer/parser state (YYLIP, YYPS, m_parser_state)
  alloc_other    allocates non-PT objects (List<>, LEX_STRING, Table_ident...)
  pt_only        only constructs PT_/PTI_ nodes and assigns $$
  header_only    no behaviour, but names server types or enum constants
                 (OPT_SESSION, TL_WRITE_DEFAULT, LEX_CSTRING, ...)
  trivial        no server references at all ($$= $1; $$= nullptr; ...)
  none           alternative without action (Bison default $$= $1)

The flags column lists every facility found, not just the primary one.

Function-like macros (MAKE_CMD, ITEMIZE, ...) and helper functions defined
in the grammar prologue (init_index_hints, case_stmt_action_then, ...) are
expanded before classification, so dependencies they hide are counted; the
helpers column says which ones an action uses.

Usage:
  yacc_action_inventory.py sql/sql_yacc.yy                 # summary
  yacc_action_inventory.py sql/sql_yacc.yy --csv out.csv   # per action
  yacc_action_inventory.py sql/sql_yacc.yy --json out.json
  yacc_action_inventory.py sql/sql_yacc.yy --list runtime  # drill down
  yacc_action_inventory.py sql/sql_yacc.yy --by-rule
  yacc_action_inventory.py sql/sql_yacc.yy --families      # per statement

Only the standard library is used.
"""

import argparse
import collections
import csv
import json
import re
import sys

CLASS_ORDER = [
    "sp",
    "runtime",
    "semantic_diag",
    "lex",
    "item",
    "contextualize",
    "thd_other",
    "lexer_state",
    "alloc_other",
    "pt_only",
    "header_only",
    "trivial",
    "none",
]

# ---------------------------------------------------------------------------
# Low level scanning
# ---------------------------------------------------------------------------


class ScanError(Exception):
    pass


def skip_c_string(text, i, quote):
    """i points at the opening quote; returns index after the closing one."""
    n = len(text)
    i += 1
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == quote:
            return i + 1
        if c == "\n" and quote == "'":
            # Not a char literal after all (e.g. an apostrophe in odd code).
            return i
        i += 1
    raise ScanError("unterminated literal")


def skip_comment(text, i):
    """If a comment starts at i, return index after it, else None."""
    if text.startswith("/*", i):
        j = text.find("*/", i + 2)
        if j < 0:
            raise ScanError("unterminated comment")
        return j + 2
    if text.startswith("//", i):
        j = text.find("\n", i)
        return len(text) if j < 0 else j
    return None


def scan_braced(text, i):
    """i points at '{'; returns index after the matching '}'.

    Understands C++ comments, string and character literals and raw strings.
    """
    n = len(text)
    depth = 0
    while i < n:
        c = text[i]
        j = skip_comment(text, i)
        if j is not None:
            i = j
            continue
        if c == "R" and text.startswith('R"', i) and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")):
            m = re.match(r'R"([^()\\\s]{0,16})\(', text[i:])
            if m:
                end = text.find(")" + m.group(1) + '"', i + m.end())
                if end < 0:
                    raise ScanError("unterminated raw string")
                i = end + len(m.group(1)) + 2
                continue
        if c == '"':
            i = skip_c_string(text, i, '"')
            continue
        if c == "'":
            # Digit separators (1'000) do not occur in the grammar; treat as char.
            i = skip_c_string(text, i, "'")
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise ScanError("unbalanced braces")


def strip_code(code):
    """Blank out comments and literals so regexes only see code."""
    out = []
    i, n = 0, len(code)
    while i < n:
        j = skip_comment(code, i)
        if j is not None:
            out.append(" ")
            i = j
            continue
        c = code[i]
        if c in "\"'":
            j = skip_c_string(code, i, c)
            out.append(c + c)
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Grammar parsing
# ---------------------------------------------------------------------------

Token = collections.namedtuple("Token", "kind value line end_line")


def split_sections(text):
    """Return (prologue_and_decls, rules, rules_start_line)."""
    marks = [m.start() for m in re.finditer(r"^%%[ \t]*$", text, re.M)]
    if not marks:
        raise ScanError("no %% separator found")
    start = marks[0] + 2
    end = marks[1] if len(marks) > 1 else len(text)
    return text[: marks[0]], text[start:end], text.count("\n", 0, start) + 1


def tokenize_rules(rules, first_line):
    toks = []
    i, n, line = 0, len(rules), first_line
    ident = re.compile(r"[A-Za-z_.][A-Za-z0-9_.]*")
    while i < n:
        c = rules[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c.isspace():
            i += 1
            continue
        j = skip_comment(rules, i)
        if j is not None:
            line += rules.count("\n", i, j)
            i = j
            continue
        if c == "{" or rules.startswith("%?{", i):
            k = i + 2 if c == "%" else i
            j = scan_braced(rules, k)
            body = rules[k:j]
            end_line = line + body.count("\n")
            toks.append(Token("action", body, line, end_line))
            line = end_line
            i = j
            continue
        if c in "\"'":
            j = skip_c_string(rules, i, c)
            toks.append(Token("sym", rules[i:j], line, line))
            i = j
            continue
        if c in ":|;":
            toks.append(Token(c, c, line, line))
            i += 1
            continue
        if c == "[":  # named reference, e.g. expr[lhs]
            j = rules.index("]", i)
            i = j + 1
            continue
        if c == "<":  # tag, e.g. $<x>$ never occurs outside actions; skip
            j = rules.index(">", i)
            i = j + 1
            continue
        if c == "%":
            m = re.match(r"%[A-Za-z_-]+", rules[i:])
            if not m:
                raise ScanError(f"line {line}: stray %")
            toks.append(Token("directive", m.group(0), line, line))
            i += m.end()
            continue
        m = ident.match(rules, i)
        if m:
            toks.append(Token("sym", m.group(0), line, line))
            i = m.end()
            continue
        raise ScanError(f"line {line}: unexpected character {c!r}")
    return toks


Alternative = collections.namedtuple("Alternative", "index line symbols actions")
Action = collections.namedtuple("Action", "code line end_line midrule")


def parse_rules(toks):
    """Returns an ordered dict rule -> list of Alternative."""
    rules = collections.OrderedDict()
    i, n = 0, len(toks)
    cur_rule = None
    alt_syms, alt_actions, alt_line = [], [], None

    def flush():
        if cur_rule is None:
            return
        actions = []
        for k, a in enumerate(alt_actions):
            pos, tok = a
            actions.append(Action(tok.value, tok.line, tok.end_line,
                                  pos < len(alt_items) - 1))
        alts = rules.setdefault(cur_rule, [])
        alts.append(Alternative(len(alts), alt_line, list(alt_syms), actions))

    alt_items = []
    while i < n:
        t = toks[i]
        if t.kind == "sym" and i + 1 < n and toks[i + 1].kind == ":":
            if cur_rule is not None and (alt_items or alt_line is not None):
                flush()
            cur_rule = t.value
            alt_syms, alt_actions, alt_items, alt_line = [], [], [], t.line
            i += 2
            continue
        if t.kind == "|":
            flush()
            alt_syms, alt_actions, alt_items, alt_line = [], [], [], t.line
        elif t.kind == ";":
            flush()
            cur_rule = None
            alt_syms, alt_actions, alt_items, alt_line = [], [], [], None
        elif t.kind == "sym":
            alt_syms.append(t.value)
            alt_items.append(t)
        elif t.kind == "action":
            alt_actions.append((len(alt_items), t))
            alt_items.append(t)
        elif t.kind == "directive":
            if t.value in ("%prec", "%dprec", "%merge") and i + 1 < n:
                i += 1  # skip its argument
        i += 1
    if cur_rule is not None and (alt_items or alt_line is not None):
        flush()
    return rules


def parse_types(decls):
    """%type <tag> sym... -> {sym: tag}."""
    types = {}
    clean = strip_code(decls)
    for m in re.finditer(r"^%(?:type|nterm)\s*<([^>]+)>(.*?)(?=^%|\Z)",
                         clean, re.M | re.S):
        for sym in m.group(2).split():
            types[sym] = m.group(1)
    return types


def parse_tokens(decls):
    clean = strip_code(decls)
    toks = set()
    for m in re.finditer(r"^%(?:token|left|right|nonassoc|precedence)\b(.*?)(?=^%|\Z)",
                         clean, re.M | re.S):
        body = re.sub(r"<[^>]*>", " ", m.group(1))
        toks.update(t for t in re.findall(r"[A-Za-z_]\w*", body))
    return toks


def parse_helpers(decls):
    """Function-like macros and functions defined in the prologue.

    Returns {name: body}.  Object-like macros (Lex, YYTHD, NEW_PTN, ...) are
    not included: the classification patterns know about them directly.
    """
    helpers = {}
    joined = re.sub(r"\\\n", " ", decls)
    for m in re.finditer(r"^[ \t]*#[ \t]*define[ \t]+(\w+)\(([^)]*)\)(.*)$",
                         joined, re.M):
        helpers[m.group(1)] = strip_code(m.group(3))
    clean = strip_code(decls)
    for m in re.finditer(
            r"^[A-Za-z_][^;{}#()]*?\b([A-Za-z_]\w*)\s*\([^;{}]*\)\s*(?:const\s*)?\{",
            clean, re.M):
        name = m.group(1)
        if name in ("if", "while", "for", "switch"):
            continue
        try:
            end = scan_braced(clean, m.end() - 1)
        except ScanError:
            continue
        helpers[name] = clean[m.end() - 1:end]
    return helpers


def expand_helpers(code, helpers, depth=4):
    """Append the bodies of helpers used by code. Returns (text, used)."""
    used, extra = [], []
    pending = [code]
    for _ in range(depth):
        nxt = []
        for text in pending:
            for name in re.findall(r"\b[A-Za-z_]\w*\b", text):
                if name in helpers and name not in used:
                    used.append(name)
                    extra.append(helpers[name])
                    nxt.append(helpers[name])
        pending = nxt
        if not pending:
            break
    return code + "\n" + "\n".join(extra), sorted(used)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

THD = r"(?:YYTHD|\bthd)"
ALLOC_RE = re.compile(
    r"(?:\bNEW_PTN\b|\bnew\s*\(\s*(?:YYMEM_ROOT|YYTHD->mem_root|thd->mem_root|"
    r"[A-Za-z_]\w*(?:->|\.)?mem_root|\*?YYMEM_ROOT)\s*\))\s*"
    r"((?:[A-Za-z_]\w*::)*[A-Za-z_]\w*)")
THD_MEMBER_RE = re.compile(THD + r"\s*->\s*(\w+)")
CALL_RE = re.compile(r"(?<![\w.>:])((?:[A-Za-z_]\w*::)*[A-Za-z_]\w*)\s*\(")
TYPE_RE = re.compile(r"\b([A-Z][A-Za-z0-9]*_[A-Za-z0-9_]+|[A-Z][a-z]+[A-Z]\w*)\b")

CXX_NOT_CALLS = {
    "if", "while", "for", "switch", "return", "sizeof", "static_cast",
    "dynamic_cast", "reinterpret_cast", "const_cast", "down_cast", "decltype",
    "alignof", "new", "delete", "catch", "assert", "defined",
    "MYSQL_YYABORT_UNLESS", "MYSQL_YYABORT", "YYABORT", "YYERROR",
    "NEW_PTN", "MYF", "STRING_WITH_LEN", "to_lex_cstring", "to_lex_string",
}

PATTERNS = {
    # flag -> regex on stripped code
    "sp": re.compile(
        r"\bsp_\w+|\bsphead\b|\bget_sp_current_parsing_ctx\b|\bsp_current_parsing_ctx\b"
        r"|\bSp_\w+|\bsp_head\b|\bsp_pcontext\b"),
    "runtime": re.compile(
        THD + r"\s*->\s*(?:variables|get_protocol|is_bootstrap_system_thread|"
        r"security_context|m_main_security_ctx|is_dd_system_thread|"
        r"is_initialize_system_thread|server_status|db\(\))"
        r"|\bglobal_system_variables\b|\bsql_mode\b|\bMODE_[A-Z_]+\b"
        r"|\bplugin_is_ready\b|\bfind_sys_var\w*\b|\bcurrent_thd\b"
        r"|\bYYCLIENT_NO_SCHEMA\b|\bopt_[a-z_]+\b|\bsystem_charset_info\b"
        r"|\bmysql_\w+_lock\b|\bhas_client_capability\b"),
    "semantic_diag": re.compile(
        r"\bmy_error\b|\bmy_message\b|\bmy_printf_error\b|\bpush_warning\w*\b"
        r"|\bpush_deprecated_warn\w*\b|\bwarn_about_deprecated\w*\b"
        r"|\bMYSQL_YYABORT_ERROR\b|\bER_[A-Z0-9_]+\b"),
    "syntax_error": re.compile(r"\bsyntax_error\w*\b|\bmy_syntax_error\b"),
    "lex": re.compile(
        r"\bLex\b|\bSelect\b|\bYYLEX\b|\blex\s*->|" + THD + r"\s*->\s*lex\b"
        r"|\bQuery_block\b|\bQuery_expression\b|\bSql_cmd_\w+|\bSQLCOM_\w+\b"
        r"|\bLEX\b"),
    "item": re.compile(r"\bItem_\w+|\bItem\s*\*"),
    "contextualize": re.compile(
        r"\bITEMIZE\b|\bCONTEXTUALIZE\w*\b|->\s*itemize\s*\(|->\s*contextualize\s*\("
        r"|\bmake_cmd\s*\(|\bmake_sql_cmd\b|\bParse_context\b"),
    "lexer_state": re.compile(
        r"\bYYLIP\b|\bYYPS\b|\bYYCSCL\b|\bYYP\b|\bm_parser_state\b"
        r"|\bLex_input_stream\b|\bget_ptr\s*\("),
    "thd": re.compile(THD + r"\b|\bTHD\b"),
}

THD_MEMBERS_COVERED = {
    "mem_root": "alloc", "lex": "lex", "variables": "runtime",
    "m_parser_state": "lexer_state", "get_protocol": "runtime",
    "is_bootstrap_system_thread": "runtime", "security_context": "runtime",
    "syntax_error": "syntax_error", "syntax_error_at": "syntax_error",
    "is_error": "thd_other",
}


CONST_RE = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")
NOT_SERVER_SYMBOL = re.compile(
    r"^(?:YY|MYSQL_YY|PT_|PTI_|ER_|SQLCOM_|MODE_|DBUG_|NEW_PTN$|MYF$|"
    r"STRING_WITH_LEN$|MAKE_CMD|ITEMIZE$|CONTEXTUALIZE)")


def classify(code, helpers, tokens):
    raw = strip_code(code)
    s, used_helpers = expand_helpers(raw, helpers)
    flags = set()
    for name, rx in PATTERNS.items():
        if rx.search(s):
            flags.add(name)

    created = [m.group(1) for m in ALLOC_RE.finditer(s)]
    created_kinds = set()
    for cls in created:
        base = cls.split("::")[-1]
        if base.startswith(("PT_", "PTI_")):
            created_kinds.add("pt")
        elif base.startswith("Item"):
            created_kinds.add("item")
            flags.add("item")
        elif base.startswith("Sql_cmd"):
            flags.add("lex")
        elif base.startswith(("sp_", "Sp_")):
            flags.add("sp")
        else:
            created_kinds.add("other")
    if "other" in created_kinds or re.search(
            r"\b(?:YYMEM_ROOT|mem_root)\b", s) and "pt" not in created_kinds:
        flags.add("alloc_other")
    if "pt" in created_kinds:
        flags.add("pt")

    thd_members = sorted(set(THD_MEMBER_RE.findall(s)))
    if any(m not in THD_MEMBERS_COVERED or THD_MEMBERS_COVERED[m] == "thd_other"
           for m in thd_members):
        flags.add("thd_other")
    # Bare THD use (passing it to a function) also counts as thd_other.
    if re.search(THD + r"\b(?!\s*->)", s.replace("THD *thd", "")):
        flags.add("thd_other")
    flags.discard("thd")

    calls = sorted({c for c in CALL_RE.findall(raw)
                    if c.split("::")[-1] not in CXX_NOT_CALLS
                    and not c.startswith(("PT_", "PTI_"))})
    # Symbols are reported for the action itself, not the expanded helpers.
    types = sorted({t for t in TYPE_RE.findall(raw) + CONST_RE.findall(raw)
                    if not NOT_SERVER_SYMBOL.match(t)
                    and t not in tokens and t not in helpers})
    if types:
        flags.add("server_symbols")

    primary = None
    for cls in CLASS_ORDER:
        if cls in flags:
            primary = cls
            break
    if primary is None:
        if "pt" in flags:
            primary = "pt_only"
        elif types:
            primary = "header_only"
        else:
            primary = "trivial"
    return {
        "primary": primary,
        "flags": sorted(flags),
        "created": sorted(set(created)),
        "thd_members": thd_members,
        "calls": calls,
        "types": types,
        "helpers": used_helpers,
    }


# ---------------------------------------------------------------------------
# Statement families
# ---------------------------------------------------------------------------


def statement_families(rules, root_rule):
    """Map rule -> family name (a statement rule) or 'shared'.

    Families are the nonterminals used in the alternatives of root_rule.
    A rule reachable from exactly one family belongs to it; a rule reachable
    from several is 'shared'; rules not under root_rule (start_entry and
    friends) are 'outside'.  Other statement rules are not walked into.
    """
    if root_rule not in rules:
        return {}
    graph = {r: {s for alt in alts for s in alt.symbols if s in rules}
             for r, alts in rules.items()}
    roots = []
    for alt in rules[root_rule]:
        for s in alt.symbols:
            if s in rules and s not in roots:
                roots.append(s)
    # Do not walk into other statements: stored-program bodies and the like
    # reach root_rule again, which would make every rule 'shared'.
    barrier = set(roots) | {root_rule}
    reach = collections.defaultdict(set)
    for root in roots:
        stack, seen = [root], set()
        while stack:
            r = stack.pop()
            if r in seen:
                continue
            seen.add(r)
            reach[r].add(root)
            stack.extend(s for s in graph.get(r, ()) if s not in barrier)
    fam = {}
    for r in rules:
        owners = reach.get(r)
        if not owners:
            fam[r] = root_rule if r == root_rule else "outside"
        elif len(owners) == 1:
            fam[r] = next(iter(owners))
        else:
            fam[r] = "shared"
    return fam


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


def build_rows(path, rules, types, families, helpers, tokens):
    rows = []
    for rule, alts in rules.items():
        for alt in alts:
            base = {
                "file": path,
                "rule": rule,
                "type": types.get(rule, ""),
                "family": families.get(rule, ""),
                "alt": alt.index,
                "rhs": " ".join(alt.symbols) or "%empty",
            }
            if not alt.actions:
                rows.append(dict(base, kind="none", line=alt.line, lines=0,
                                 primary="none", flags=[], created=[],
                                 thd_members=[], calls=[], types=[],
                                 helpers=[]))
                continue
            for act in alt.actions:
                info = classify(act.code, helpers, tokens)
                rows.append(dict(base,
                                 kind="midrule" if act.midrule else "final",
                                 line=act.line,
                                 lines=act.end_line - act.line + 1,
                                 **info))
    return rows


def pct(a, b):
    return f"{100.0 * a / b:5.1f}%" if b else "   - "


def print_summary(rows, rules, top):
    actions = [r for r in rows if r["primary"] != "none"]
    total_lines = sum(r["lines"] for r in actions)
    print(f"rules: {len(rules)}   alternatives: "
          f"{sum(len(a) for a in rules.values())}   actions: {len(actions)} "
          f"({sum(1 for r in actions if r['kind'] == 'midrule')} mid-rule)   "
          f"action lines: {total_lines}")
    print()
    print("Primary class (first matching, hardest first):")
    print(f"  {'class':<15}{'actions':>9}{'':>8}{'lines':>8}{'':>8}")
    by = collections.Counter(r["primary"] for r in rows)
    lines = collections.Counter()
    for r in rows:
        lines[r["primary"]] += r["lines"]
    for cls in CLASS_ORDER:
        n = by.get(cls, 0)
        denom = len(rows) if cls == "none" else len(actions)
        print(f"  {cls:<15}{n:>9}{pct(n, denom):>8}{lines[cls]:>8}"
              f"{pct(lines[cls], total_lines):>8}")
    print()
    print("Flags (non-exclusive, share of actions):")
    fl = collections.Counter(f for r in actions for f in r["flags"])
    for f, n in fl.most_common():
        print(f"  {f:<15}{n:>9}{pct(n, len(actions)):>8}")
    print()

    def top_counter(key, title):
        c = collections.Counter(x for r in actions for x in r[key])
        print(f"{title} (top {top}, by number of actions):")
        for name, n in c.most_common(top):
            print(f"  {n:>6}  {name}")
        print()

    top_counter("thd_members", "THD members used")
    top_counter("created", "Classes allocated in actions")
    top_counter("calls", "Functions / methods called")
    top_counter("types", "Server types and constants referenced")
    top_counter("helpers", "Grammar-local macros/helpers used")

    print(f"Rules with most non-PT actions (top {top}):")
    hard = collections.Counter()
    for r in actions:
        if r["primary"] not in ("pt_only", "trivial"):
            hard[r["rule"]] += 1
    for rule, n in hard.most_common(top):
        print(f"  {n:>6}  {rule}")


def print_by_rule(rows):
    grouped = collections.OrderedDict()
    for r in rows:
        grouped.setdefault(r["rule"], []).append(r)
    rank = {c: i for i, c in enumerate(CLASS_ORDER)}
    print(f"{'rule':<45}{'type':<28}{'worst':<15}{'acts':>5}{'hard':>5}  family")
    for rule, rs in grouped.items():
        acts = [r for r in rs if r["primary"] != "none"]
        worst = min((r["primary"] for r in rs), key=rank.get)
        hard = sum(1 for r in acts if r["primary"] not in ("pt_only", "trivial"))
        print(f"{rule:<45}{rs[0]['type'][:27]:<28}{worst:<15}"
              f"{len(acts):>5}{hard:>5}  {rs[0]['family']}")


def print_families(rows):
    fam = collections.defaultdict(collections.Counter)
    for r in rows:
        if r["primary"] != "none":
            fam[r["family"] or "?"][r["primary"]] += 1
    cols = [c for c in CLASS_ORDER if c != "none"]
    short = {"semantic_diag": "diag", "contextualize": "ctx",
             "thd_other": "thd", "lexer_state": "lexer",
             "alloc_other": "alloc", "pt_only": "pt", "header_only": "hdr"}
    print(f"{'family':<34}{'total':>6}{'hard':>6} " +
          "".join(f"{short.get(c, c):>8}" for c in cols))
    order = sorted(fam.items(), key=lambda kv: -sum(kv[1].values()))
    for name, c in order:
        total = sum(c.values())
        hard = total - c["pt_only"] - c["trivial"]
        print(f"{name[:33]:<34}{total:>6}{hard:>6} " +
              "".join(f"{c.get(k, 0):>8}" for k in cols))


def print_list(rows, cls, show_code, rules_text):
    for r in rows:
        if r["primary"] != cls and cls not in r["flags"]:
            continue
        print(f"{r['file']}:{r['line']}: {r['rule']} #{r['alt']} "
              f"[{r['kind']}] primary={r['primary']} flags={','.join(r['flags'])}")
        print(f"    rhs: {r['rhs']}")
        if r["thd_members"]:
            print(f"    thd: {', '.join(r['thd_members'])}")
        if r["created"]:
            print(f"    new: {', '.join(r['created'])}")
        if r["helpers"]:
            print(f"    via: {', '.join(r['helpers'])}")
        if show_code:
            lines = rules_text[r["file"]].splitlines()
            for ln in range(r["line"], r["line"] + r["lines"]):
                print(f"    | {lines[ln - 1]}")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("grammar", nargs="+", help="Bison .yy file(s)")
    ap.add_argument("--csv", metavar="FILE", help="write per-action CSV")
    ap.add_argument("--json", metavar="FILE", help="write per-action JSON")
    ap.add_argument("--rule", metavar="REGEX",
                    help="only rules whose name matches REGEX")
    ap.add_argument("--list", metavar="CLASS_OR_FLAG",
                    help="list actions with this primary class or flag")
    ap.add_argument("--code", action="store_true",
                    help="with --list, print the action code")
    ap.add_argument("--by-rule", action="store_true",
                    help="one line per rule with its worst class")
    ap.add_argument("--families", action="store_true",
                    help="counts per statement family")
    ap.add_argument("--root", default="simple_statement",
                    help="rule whose alternatives define statement families "
                         "(default: simple_statement)")
    ap.add_argument("--top", type=int, default=25,
                    help="entries in top-N lists (default 25)")
    args = ap.parse_args()

    all_rows, all_rules, texts = [], collections.OrderedDict(), {}
    for path in args.grammar:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        texts[path] = text
        try:
            decls, rules_txt, first_line = split_sections(text)
            rules = parse_rules(tokenize_rules(rules_txt, first_line))
        except ScanError as e:
            sys.exit(f"{path}: {e}")
        types = parse_types(decls)
        families = statement_families(rules, args.root)
        if args.rule:
            rx = re.compile(args.rule)
            rules = collections.OrderedDict(
                (k, v) for k, v in rules.items() if rx.search(k))
        all_rows.extend(build_rows(path, rules, types, families,
                                   parse_helpers(decls), parse_tokens(decls)))
        for k, v in rules.items():
            all_rules[f"{path}:{k}" if len(args.grammar) > 1 else k] = v

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            fields = ["file", "line", "lines", "rule", "alt", "kind", "rhs",
                      "type", "family", "primary", "flags", "created",
                      "thd_members", "calls", "types", "helpers"]
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            for r in all_rows:
                w.writerow({k: (" ".join(v) if isinstance(v, list) else v)
                            for k, v in r.items() if k in fields})
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(all_rows, f, indent=1)

    if args.list:
        print_list(all_rows, args.list, args.code, texts)
    elif args.by_rule:
        print_by_rule(all_rows)
    elif args.families:
        print_families(all_rows)
    else:
        print_summary(all_rows, all_rules, args.top)


if __name__ == "__main__":
    main()
