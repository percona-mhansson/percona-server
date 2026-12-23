#!/usr/bin/env python3
"""Gate on the set of LALR conflicts in the server's Bison grammars.

`%expect 37` in sql_yacc.yy only makes Bison fail when the *number* of
shift/reduce conflicts changes. A change that removes one conflict and adds
another passes unnoticed, and conflicts that %left/%right/%prec resolve are
not counted at all. This script records every conflict, both kinds, by what
it is (lookahead token, the rules involved, the state's kernel items)
rather than by state or rule number, and compares that against a baseline
checked into the source tree.

Subcommands:

  check    Run Bison, compare with the baselines, exit 1 on any difference.
  update   Run Bison and rewrite the baselines.
  show     Print the conflicts of one grammar file.

Usage (from the source root):

  grammar_conflicts.py check
  grammar_conflicts.py check --explain    # add Bison counterexamples (slow)
  grammar_conflicts.py update
  grammar_conflicts.py show sql/sql_yacc.yy

By default the grammars are sql/sql_yacc.yy and sql/sql_hints.yy, and the
baselines are libmysqlparser-project/grammar-conflicts/<grammar>.conflicts.

Only the standard library is used. Bison 3.0.4 or later is needed (the
minimum the build accepts); the report format was checked with 3.8.2.
"""

import argparse
import collections
import os
import re
import shutil
import subprocess
import sys
import tempfile

DEFAULT_GRAMMARS = ["sql/sql_yacc.yy", "sql/sql_hints.yy"]
BASELINE_DIR = "libmysqlparser-project/grammar-conflicts"
SCRIPT = "libmysqlparser-project/scripts/grammar_conflicts.py"

# ---------------------------------------------------------------------------
# Running Bison
# ---------------------------------------------------------------------------


def run_bison(bison, grammar, workdir, counterexamples=False):
    """Run Bison on grammar; return (report_text, stderr, returncode).

    The generated parser goes to workdir and is thrown away.  A wrong
    %expect count makes Bison exit with an error, but it still writes the
    report, and the report is what we compare.
    """
    base = os.path.join(workdir, os.path.basename(grammar))
    report = base + ".output"
    cmd = [bison, "--yacc", "-o", base + ".cc", "--defines=" + base + ".h",
           "--report-file=" + report]
    if counterexamples:
        cmd += ["-Wcounterexamples", "--report=state,solved,cex"]
    else:
        cmd += ["-Wnone", "--report=state,solved"]
    cmd.append(grammar)
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True)
    if not os.path.exists(report):
        sys.exit(f"{' '.join(cmd)}\nfailed without a report:\n{proc.stderr}")
    with open(report, encoding="utf-8", errors="replace") as f:
        return f.read(), proc.stderr, proc.returncode


# ---------------------------------------------------------------------------
# Parsing the report
# ---------------------------------------------------------------------------


def normalize(text):
    """Make rule text independent of Bison version and numbering."""
    text = text.replace("\u2022", ".")        # item dot, 3.8 prints '•'
    text = text.replace("\u03b5", "%empty")   # empty rule, 3.8 prints 'ε'
    text = re.sub(r"\$@\d+", "$@", text)      # mid-rule action symbols
    text = re.sub(r"(?<![\w$])@\d+", "@", text)
    return " ".join(text.split())


RULE_RE = re.compile(r"^\s*(\d+)\s+(\S+):\s*(.*)$")
RULE_CONT_RE = re.compile(r"^\s*(\d+)\s+\|\s*(.*)$")
SHIFT_RE = re.compile(r"^\s+(\S+)\s+shift, and go to state \d+")
REDUCE_RE = re.compile(r"^\s+(\S+)\s+reduce using rule (\d+) \(")
LOSER_RE = re.compile(r"^\s+(\S+)\s+\[reduce using rule (\d+) \(")
SOLVED_RE = re.compile(
    r"^\s+Conflict between rule (\d+) and token (\S+) resolved as (.*?)\.?$")


def parse_grammar_section(lines):
    """Rule number -> (lhs, normalized rhs) from the 'Grammar' section."""
    rules = {}
    in_grammar = False
    lhs = None
    for line in lines:
        if line.startswith("Grammar"):
            in_grammar = True
            continue
        if not in_grammar:
            continue
        if line and not line[0].isspace():
            break  # next section ("Terminals, with rules where they appear")
        m = RULE_RE.match(line)
        if m:
            lhs = m.group(2)
            rules[int(m.group(1))] = (lhs, normalize(m.group(3)))
            continue
        m = RULE_CONT_RE.match(line)
        if m and lhs is not None:
            rules[int(m.group(1))] = (lhs, normalize(m.group(2)))
    return rules


def split_states(lines):
    """Yields (state_number, body_lines)."""
    cur, body = None, []
    for line in lines:
        m = re.match(r"^State (\d+)$", line)
        if m:
            if cur is not None:
                yield cur, body
            cur, body = int(m.group(1)), []
        elif cur is not None:
            body.append(line)
    if cur is not None:
        yield cur, body


Conflict = collections.namedtuple("Conflict", "kind head kernel state")


def rule_text(rules, num):
    lhs, rhs = rules[num]
    return normalize(f"{lhs}: {rhs}")


def parse_report(text):
    """Returns a list of Conflict.

    kind is 'S/R' or 'R/R' for conflicts Bison reports (and %expect counts),
    or 'prec' for conflicts resolved by precedence or associativity.
    """
    lines = text.splitlines()
    rules = parse_grammar_section(lines)
    out = []
    for state, body in split_states(lines):
        kernel, shifts, reduces, losers, solved = [], set(), {}, [], []
        lhs = None
        for line in body:
            m = RULE_RE.match(line)
            if m and ("\u2022" in line or " . " in line or line.rstrip().endswith(".")):
                lhs = m.group(2)
                kernel.append(normalize(f"{lhs}: {m.group(3)}"))
                continue
            m = RULE_CONT_RE.match(line)
            if m and lhs is not None:
                kernel.append(normalize(f"{lhs}: {m.group(2)}"))
                continue
            m = LOSER_RE.match(line)
            if m:
                losers.append((m.group(1), int(m.group(2))))
                continue
            m = SHIFT_RE.match(line)
            if m:
                shifts.add(m.group(1))
                continue
            m = REDUCE_RE.match(line)
            if m:
                reduces[m.group(1)] = int(m.group(2))
                continue
            m = SOLVED_RE.match(line)
            if m:
                solved.append((int(m.group(1)), m.group(2), m.group(3)))
        # Lookahead sets ([A, B, ...]) are noise for identifying a state.
        kernel = tuple(re.sub(r"\s*\[.*\]$", "", k) for k in kernel)

        for token, loser in losers:
            if token in shifts:
                kind, winner = "S/R", "shift"
            else:
                win = reduces.get(token, reduces.get("$default"))
                kind = "R/R"
                winner = ("reduce " + rule_text(rules, win)) if win is not None \
                    else "?"
            head = (f"{kind} on {token}: {winner}, "
                    f"not reduce {rule_text(rules, loser)}")
            out.append(Conflict(kind, head, kernel, state))
        for num, token, how in solved:
            head = (f"prec on {token}: {rule_text(rules, num)} "
                    f"resolved as {normalize(how)}")
            out.append(Conflict("prec", head, kernel, state))
    return out


# ---------------------------------------------------------------------------
# Baseline format
# ---------------------------------------------------------------------------


def entry_text(c):
    return "\n".join([c.head] + ["    in " + k for k in c.kernel])


def counts(conflicts):
    c = collections.Counter(x.kind for x in conflicts)
    return c["S/R"], c["R/R"], c["prec"]


def render_baseline(grammar, conflicts):
    sr, rr, prec = counts(conflicts)
    header = [
        f"# LALR conflicts in {grammar}, as reported by Bison.",
        f"# Regenerate with: {SCRIPT} update",
        "#",
        "# Each entry is one conflict in one parser state:",
        "#   S/R, R/R  unresolved; Bison picks the first action, %expect",
        "#             counts these",
        "#   prec      resolved by %left/%right/%nonassoc/%prec",
        "# followed by the kernel items of the state ('in ...').",
        "#",
        f"# shift/reduce: {sr}   reduce/reduce: {rr}   "
        f"resolved by precedence: {prec}",
        "",
    ]
    entries = sorted(entry_text(c) for c in conflicts)
    return "\n".join(header) + "\n".join(e + "\n" for e in entries)


def parse_baseline(text):
    """Returns a Counter of entry texts."""
    entries, cur = collections.Counter(), []
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        if line.startswith("    in "):
            cur.append(line)
        else:
            if cur:
                entries["\n".join(cur)] += 1
            cur = [line]
    if cur:
        entries["\n".join(cur)] += 1
    return entries


def baseline_path(source_root, grammar):
    return os.path.join(source_root, BASELINE_DIR,
                        os.path.basename(grammar) + ".conflicts")


# ---------------------------------------------------------------------------
# Counterexamples
# ---------------------------------------------------------------------------


def print_counterexamples(bison, grammar, added):
    """Print Bison's counterexamples for the states of the added entries."""
    states = sorted({c.state for c in added if c.kind != "prec"})
    if not states:
        print("  (no new unresolved conflicts; Bison gives counterexamples "
              "only for those)")
        return
    print(f"  running Bison with -Wcounterexamples on {grammar}; "
          f"this can take minutes ...")
    sys.stdout.flush()
    with tempfile.TemporaryDirectory() as tmp:
        report, _, _ = run_bison(bison, grammar, tmp, counterexamples=True)
    wanted = set(states)
    for state, body in split_states(report.splitlines()):
        if state in wanted:
            print(f"\n  State {state}")
            for line in body:
                if line.strip():
                    print("  " + line[:200])


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def analyze(bison, grammar):
    with tempfile.TemporaryDirectory() as tmp:
        report, stderr, rc = run_bison(bison, grammar, tmp)
    return parse_report(report), stderr.strip(), rc


def cmd_show(args):
    for grammar in args.grammars:
        conflicts, stderr, _ = analyze(args.bison, grammar)
        if stderr:
            print(stderr, file=sys.stderr)
        sys.stdout.write(render_baseline(grammar, conflicts))


def cmd_update(args):
    for grammar in args.grammars:
        conflicts, stderr, _ = analyze(args.bison,
                                       os.path.join(args.source_root, grammar))
        path = baseline_path(args.source_root, grammar)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(render_baseline(grammar, conflicts))
        sr, rr, prec = counts(conflicts)
        print(f"{os.path.relpath(path, args.source_root)}: shift/reduce {sr}, "
              f"reduce/reduce {rr}, precedence {prec}")
        if stderr:
            print(stderr)


def cmd_check(args):
    failed = False
    for grammar in args.grammars:
        src = os.path.join(args.source_root, grammar)
        path = baseline_path(args.source_root, grammar)
        rel = os.path.relpath(path, args.source_root)
        if not os.path.exists(path):
            print(f"FAIL {grammar}: no baseline {rel}; "
                  f"run '{SCRIPT} update'")
            failed = True
            continue
        conflicts, stderr, rc = analyze(args.bison, src)
        with open(path, encoding="utf-8") as f:
            expected = parse_baseline(f.read())
        actual = collections.Counter(entry_text(c) for c in conflicts)
        removed = expected - actual
        added = actual - expected
        sr, rr, prec = counts(conflicts)
        summary = (f"shift/reduce {sr}, reduce/reduce {rr}, "
                   f"precedence {prec}")
        if not removed and not added:
            print(f"ok   {grammar}: {summary}")
            if rc != 0:
                # Same conflicts, yet Bison failed: e.g. a stale %expect.
                print(f"FAIL {grammar}: Bison exited with {rc}:\n{stderr}")
                failed = True
            continue
        failed = True
        print(f"FAIL {grammar}: conflicts differ from {rel} ({summary})")
        if stderr:
            print("  Bison: " + stderr.replace("\n", "\n  Bison: "))
        for title, entries in (("no longer present", removed),
                               ("new", added)):
            if not entries:
                continue
            print(f"\n  {sum(entries.values())} {title}:")
            for e in sorted(entries.elements()):
                print("  " + ("-" if title.startswith("no") else "+") + " " +
                      e.replace("\n", "\n    "))
        if args.explain:
            new = [c for c in conflicts if entry_text(c) in added]
            print_counterexamples(args.bison, src, new)
        print(f"\n  If the change is intended, run '{SCRIPT} update' and "
              f"commit {rel}.")
        print("  Also adjust %expect in the grammar if the number of "
              "shift/reduce conflicts changed.")
    return 1 if failed else 0


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.required = True
    for name in ("check", "update", "show"):
        p = sub.add_parser(name)
        p.add_argument("--bison", default=os.environ.get("BISON", "bison"),
                       help="Bison executable (default: $BISON or 'bison')")
        if name == "show":
            p.add_argument("grammars", nargs="+", help="grammar file(s)")
            continue
        p.add_argument("--source-root", default=".",
                       help="source tree root (default: current directory)")
        p.add_argument("grammars", nargs="*", default=DEFAULT_GRAMMARS,
                       help="grammar files relative to the source root "
                            f"(default: {' '.join(DEFAULT_GRAMMARS)})")
        if name == "check":
            p.add_argument("--explain", action="store_true",
                           help="on failure, print Bison counterexamples for "
                                "new unresolved conflicts (needs Bison 3.7 or "
                                "later; takes minutes for sql_yacc.yy)")
    args = ap.parse_args()
    if shutil.which(args.bison) is None and not os.path.exists(args.bison):
        sys.exit(f"Bison not found: {args.bison}")
    if args.cmd == "show":
        cmd_show(args)
    elif args.cmd == "update":
        cmd_update(args)
    else:
        sys.exit(cmd_check(args))


if __name__ == "__main__":
    main()
