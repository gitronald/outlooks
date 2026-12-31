"""``outlooks`` — the Outlook mailbox archive and the skill that drives it.

    outlooks import [<capture-dir-or-file> ...] [--replace]
    outlooks coverage [--since YYYY-MM-DD] [--ledger <ledger.csv>]
    outlooks due [--ledger <ledger.csv>]
    outlooks ledger [--outcome WORD ...] [--since YYYY-MM-DD] [--wide]
    outlooks thread <internetMessageId | key prefix>
    outlooks senders [--since YYYY-MM-DD]
    outlooks save <message.json> [--text <attachment.txt>] | <hits.json> --hits
    outlooks render <message.json> --out <dir> [--text <att.txt>]
    outlooks split <name> --match <term> [--since] [--batches <dir>]
    outlooks check <name>
    outlooks lookup-reset <name>
    outlooks worklist --after YYYY-MM-DD --before YYYY-MM-DD --out <dir>
    outlooks uri <worklist> <NAME>
    outlooks totals [<prefix> ...] | --check AFTER BEFORE
    outlooks audit <prefix> [--sweep <file>]
    outlooks windows init|fill|split|batches|remaining
    outlooks hash <internetMessageId>
    outlooks hook [--apply]
    outlooks config
    outlooks doctor
    outlooks skill | doc | install | uninstall    (from pkgskills)

Each command imports its working module inside the body, so ``--help`` and any
single command stay cheap. Every setting comes from ``[tool.outlooks]``
(``outlooks config``).

Internal: not part of the Python API a consuming repo may import (the
README's "Python API" lists what is). The CLI is this module's interface.
"""

from __future__ import annotations

from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from pkgskills import register

from outlooks.host import HOST

if TYPE_CHECKING:
    from outlooks.capture import Capture
    from outlooks.window_plan import Plan

app = typer.Typer(
    help="Archive and read an Outlook mailbox through the Microsoft 365 connector.",
    no_args_is_help=True,
)

# How many differing fields a DIFFERS line names before it counts the rest.
DIFFERS_SHOWN = 5


def _fail(message: object) -> typer.Exit:
    typer.echo(f"Error: {message}", err=True)
    return typer.Exit(1)


def _ledger(ledger: Path | None) -> Path:
    """The sweep's ledger: ``--ledger``, or ``ledger.csv`` in ``archive_dir``."""
    from outlooks import coverage as cv

    if ledger is not None and not ledger.is_file():
        raise _fail(f"{ledger} is not a file; --ledger names the sweep's ledger")
    return ledger or cv.ledger_csv()


def _width() -> int | None:
    """The terminal's width, or None when output is not a terminal.

    Piped output (an agent's shell, a file) is read in full, so it is never
    cut; ``COLUMNS`` set by hand still sets a width.
    """
    import os
    import shutil
    import sys

    if "COLUMNS" in os.environ or sys.stdout.isatty():
        return shutil.get_terminal_size().columns
    return None


def _mailbox(mailbox: str | None) -> str:
    from outlooks import config

    try:
        return (mailbox or config.archive_mailbox()).lower()
    except config.ConfigError as e:
        raise _fail(e) from None


def _version() -> str:
    try:
        return metadata.version("outlooks")
    except metadata.PackageNotFoundError:
        return "0+unknown"


def _version_callback(value: bool) -> None:
    """Print `outlooks X.Y.Z` on one plain line and exit."""
    if value:
        typer.echo(f"outlooks {_version()}")
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show the installed outlooks version and exit.",
    ),
) -> None:
    pass


@app.command("import")
def import_(
    paths: Annotated[
        list[Path] | None,
        typer.Argument(help="Capture files or directories (default: the hook's)."),
    ] = None,
    mailbox: Annotated[str | None, typer.Option(help="Mailbox to import.")] = None,
    replace: Annotated[
        bool,
        typer.Option(
            "--replace",
            help="Rewrite stored hits and messages that differ from the capture.",
        ),
    ] = False,
) -> None:
    """Archive the capture hook's files and record the complete window pulls."""
    from outlooks import capture as cp
    from outlooks import config
    from outlooks import coverage as cv
    from outlooks.timestamps import fmt_ts

    box = _mailbox(mailbox)
    captures, other = cp.load_captures(paths or [config.captured_dir()])
    done = cp.import_captures(captures, mailbox=box, replace=replace)
    typer.echo(
        f"{len(captures)} captures ({done.other_mailbox} other mailbox), "
        f"{len(other)} other files skipped"
    )
    if done.duplicates:
        typer.echo(
            f"  {len(done.duplicates)} DUPLICATE captures of a call already "
            "captured, skipped: a second hook captures the connector tools; "
            "`uv run outlooks hook` names it"
        )
    for path in done.lost:
        typer.echo(
            f"  LOST capture (its output can't be recovered; call again): {path}"
        )
    typer.echo(f"hits: {done.hits_added} added, {done.hits_known} known")
    for mid, old, new in done.hits_replaced:
        moved = f" -> {new}" if new != old else ""
        typer.echo(f"  REPLACED hit {mid} in {old}{moved}")
    typer.echo(
        f"messages: {done.messages_written} written, "
        f"{done.messages_unchanged} unchanged"
    )
    for path in done.messages_replaced:
        typer.echo(f"  REPLACED message from {path}")
    for path, fields in done.messages_differ:
        shown = ", ".join(fields[:DIFFERS_SHOWN])
        if len(fields) > DIFFERS_SHOWN:
            shown += f" (+{len(fields) - DIFFERS_SHOWN} more)"
        where = f" in {shown}" if shown else ""
        typer.echo(f"  DIFFERS from the stored copy{where}: {path}")
    typer.echo(f"attachment texts: {done.attachments_written} written")
    for path in done.attachments_unmatched:
        typer.echo(f"  UNMATCHED attachment read (its message not read): {path}")
    for path, why in done.attachments_refused:
        typer.echo(f"  REFUSED attachment read ({why}): {path}")
    _report_round(captures)
    found = cv.windows(captures, box)
    try:
        rows = cv.record(found)
    except cv.CoverageError as e:
        raise _fail(e) from None
    # Only an incomplete window outside the recorded coverage needs paging; one
    # inside it is a probe or a superseded pull, so it is counted, not listed.
    spans = cv.merge([r for r in cv.read_rows() if r["mailbox"] == box])
    recorded = {(r["after"], r["before"], r["total"]) for r in rows}
    known = inside = 0
    for w in found:
        if w.complete:
            row = w.row()
            known += (row["after"], row["before"], row["total"]) not in recorded
        elif any(a <= w.after and w.end <= b for a, b in spans):
            inside += 1
        else:
            got = (
                f"{len(w.offsets)} offsets captured, its last page missing"
                if w.total is None
                else f"{len(w.offsets)} of {w.total} offsets captured"
            )
            typer.echo(f"  INCOMPLETE window {fmt_ts(w.after)}: {got}")
    for row in rows:
        typer.echo(
            f"  COVERED {row['after']} to {row['before']}: "
            f"{row['total']} copies, {row['messages']} messages"
        )
    typer.echo(f"coverage: {len(rows)} windows recorded")
    if known or inside:
        typer.echo(
            f"  ({known} complete windows already recorded; {inside} incomplete "
            f"windows inside recorded coverage not listed)"
        )


def _report_round(captures: list[Capture]) -> None:
    """The last round of readers: its rate, and any reader's parallel reads."""
    from outlooks import worklist as wl

    found = wl.last_round(captures)
    if found is None:
        return
    seconds = int((found.end - found.start).total_seconds())
    typer.echo(
        f"last read round: {found.readers} reader{'s' * (found.readers != 1)}, "
        f"{found.reads} read{'s' * (found.reads != 1)} in "
        f"{seconds // 60}m{seconds % 60:02d}s ({found.per_minute:.0f} a minute)"
    )
    if found.parallel:
        typer.echo(
            f"  PARALLEL reads by {len(found.parallel)} of {found.readers} readers "
            f"({sum(found.parallel.values())} made while another was in flight): "
            "the brief allows one call at a time"
        )


@app.command()
def coverage(
    mailbox: Annotated[str | None, typer.Option(help="Mailbox to report.")] = None,
    since: Annotated[
        str | None,
        typer.Option(help="Report gaps from this date (default: the first row)."),
    ] = None,
    ledger: Annotated[
        Path | None,
        typer.Option(help="The sweep's ledger (default: ledger.csv in archive_dir)."),
    ] = None,
) -> None:
    """Report which windows the archive holds completely, and the gaps (read-only)."""
    from datetime import datetime

    from outlooks import config, store
    from outlooks import coverage as cv

    box = _mailbox(mailbox)
    start = None
    if since:
        try:
            start = datetime.fromisoformat(since).replace(tzinfo=config.zone())
        except ValueError:
            raise _fail(f"{since!r} is not a YYYY-MM-DD date") from None
    ledger_path = _ledger(ledger)
    hits = store.load_hits()
    lines = cv.report(
        box,
        cv.read_rows(),
        hits,
        set(store.load_messages()),
        cv.read_rows(ledger_path),
        since=start,
        skipped=cv.mass_copies(hits, cv.read_rows(cv.mass_sends_csv())),
    )
    typer.echo("\n".join(lines))


@app.command()
def due(
    mailbox: Annotated[str | None, typer.Option(help="Mailbox to check.")] = None,
    ledger: Annotated[
        Path | None,
        typer.Option(help="The sweep's ledger (default: ledger.csv in archive_dir)."),
    ] = None,
) -> None:
    """Say when the next scheduled sweep is due (read-only); exit 0 when due now."""
    from datetime import UTC, datetime

    from outlooks import cadence, config, store
    from outlooks import coverage as cv
    from outlooks.timestamps import fmt_ts

    box = _mailbox(mailbox)
    try:
        steps = cadence.parse(config.settings().sweep_cadence)
    except config.ConfigError as e:
        raise _fail(e) from None
    ledger_rows = cv.read_rows(_ledger(ledger))
    now = datetime.now(UTC)
    covered = cv.merge([r for r in cv.read_rows() if r["mailbox"] == box])
    last = covered[-1][1] if covered else None
    mark = cv.high_water(ledger_rows, box)
    lag = cv.unclassified(box, covered, store.load_hits(), ledger_rows, mark)
    when = cadence.next_due(steps, last, lag, now)
    local = cv.local_time
    force = cadence.in_force(steps, now)
    described = "; ".join(s.describe() for s in steps) or "(unset)"
    lines = [
        f"cadence                 {described}",
        f"in force now            {force.describe() if force else '(none)'}",
        f"last sweep              {local(last) if last else '(no coverage)'}",
        f"ledger high-water mark  {local(mark) if mark else '(no rows)'}",
        f"unclassified            {lag}",
    ]
    due_now = when is not None and when <= now
    if when is None:
        lines.append("next sweep due          never")
    elif due_now:
        lines.append("next sweep due          now")
    else:
        lines.append(f"next sweep due          {fmt_ts(when)}")
    typer.echo("\n".join(lines))
    if not due_now:
        raise typer.Exit(1)


@app.command("ledger")
def ledger_(
    mailbox: Annotated[str | None, typer.Option(help="Mailbox to read.")] = None,
    ledger: Annotated[
        Path | None,
        typer.Option(help="The sweep's ledger (default: ledger.csv in archive_dir)."),
    ] = None,
    outcome: Annotated[
        list[str] | None,
        typer.Option(help="List the rows with this outcome word (repeatable)."),
    ] = None,
    since: Annotated[
        str | None,
        typer.Option(help="Keep rows received on or after YYYY-MM-DD."),
    ] = None,
    wide: Annotated[
        bool,
        typer.Option(
            "--wide",
            help="Print long values in full (always, when output is not a terminal).",
        ),
    ] = False,
) -> None:
    """Count the ledger's rows by outcome, or list one outcome's rows (read-only)."""
    from outlooks import coverage as cv
    from outlooks import ledger as lg
    from outlooks import worklist as wl
    from outlooks.thread import archive

    box = _mailbox(mailbox)
    start = None
    if since:
        try:
            start = wl.bound(since)
        except wl.WorklistError as e:
            raise _fail(e) from None
    path = _ledger(ledger)
    all_rows = cv.read_rows(path)
    rows = lg.select(all_rows, box, start)
    scope = f" since {since}" if since else ""
    if not outcome:
        typer.echo(f"ledger {path} for {box}{scope}")
        for word, n in lg.counts(rows):
            typer.echo(f"{n:6}  {word}")
        typer.echo(f"{len(rows):6}  total")
        return
    words = set(outcome)
    listed = [r for r in rows if r.get("outcome") in words]
    if not listed:
        known = ", ".join(word for word, _ in lg.counts(rows)) or "none"
        typer.echo(
            f"no rows with outcome {', '.join(sorted(words))}{scope}; "
            f"the ledger's outcomes: {known}"
        )
        return
    columns = list(all_rows[0])
    # The archive is read only for a column the ledger lacks.
    payloads = archive() if lg.fallback(columns) else {}
    table = lg.table(listed, columns, payloads, show_outcome=len(words) > 1)
    limit = None if wide else _width()
    typer.echo("\n".join(lg.render(table, limit)))
    typer.echo(f"{len(listed)} row{'s' * (len(listed) != 1)}")


@app.command()
def thread(
    message: Annotated[
        str,
        typer.Argument(
            help="An internetMessageId, or 6+ characters of its archive key."
        ),
    ],
) -> None:
    """Print an archived message's thread, oldest first, and who wrote last."""
    from outlooks import config, store
    from outlooks import thread as th
    from outlooks.coverage import local_time
    from outlooks.ledger import cut

    payloads = th.archive()
    try:
        mid = th.resolve(message, payloads)
    except th.ThreadError as e:
        raise _fail(e) from None
    entries = th.thread(mid, payloads)
    width = _width()
    typer.echo(
        f"thread of {store.id_hash(mid)} ({len(entries)} "
        f"message{'s' * (len(entries) != 1)}, "
        f"{config.zone_label(entries[-1].received)})"
    )
    for e in entries:
        mark = "*" if e.is_target else " "
        note = "  (matched by subject)" if e.by_subject else ""
        head = f"{mark} {local_time(e.received)}  {e.direction:3}  {e.sender}  "
        # A cut takes the subject's end, so the note always shows.
        head += e.subject if width is None else cut(e.subject, width - len(head + note))
        typer.echo(f"{head}{note}")
        if e.first_line:
            line = f"      {e.first_line}"
            typer.echo(line if width is None else cut(line, width))
    last = entries[-1]
    typer.echo(
        f"last written by {last.sender or '(no sender)'} ({last.direction}) "
        f"at {local_time(last.received)}"
    )


@app.command()
def senders(
    mailbox: Annotated[str | None, typer.Option(help="Mailbox to report.")] = None,
    since: Annotated[
        str | None,
        typer.Option(help="Count hits received on or after YYYY-MM-DD."),
    ] = None,
) -> None:
    """Count the inbound hits by sender; mark each as the settings list it."""
    from datetime import date

    from outlooks import senders as sd
    from outlooks.detail import printable

    box = _mailbox(mailbox)
    start = None
    if since:
        try:
            start = date.fromisoformat(since)
        except ValueError:
            raise _fail(f"{since!r} is not a YYYY-MM-DD date") from None
    found = sd.senders(box, start)
    scope = f" since {start.isoformat()}" if start else ""
    total = sum(s.count for s in found)
    typer.echo(f"senders for {box}{scope}: {total} inbound hits")
    for s in found:
        address = printable(s.address) if s.address else "(no sender)"
        typer.echo(f"{s.count:6}  {s.mark:8}  {address}")
    unlisted = sum(1 for s in found if s.mark == "unlisted")
    typer.echo(
        f"{unlisted} unlisted; a notifier, not a person, belongs in "
        "system_senders when it speaks for us, and in notice_senders when it "
        "only writes to us"
    )


@app.command()
def save(
    payload: Annotated[
        Path,
        typer.Argument(
            help="A read_resource message JSON, or with --hits a search page."
        ),
    ],
    text: Annotated[
        list[Path] | None,
        typer.Option(help="Attachment text, in attachment order (repeatable)."),
    ] = None,
    hits: Annotated[
        bool, typer.Option("--hits", help="PAYLOAD is a list of search hits.")
    ] = False,
    mailbox: Annotated[
        str | None,
        typer.Option(help="Mailbox the hits came from (default: the uri's owner)."),
    ] = None,
) -> None:
    """Add a hand-saved message or search page to the archive (sessions use import)."""
    import json

    from outlooks import store

    try:
        data = json.loads(payload.read_text(encoding="utf-8"))
        if hits:
            if not isinstance(data, list):
                raise store.StoreError("--hits takes a JSON list of search hits")
            counts = store.save_hits(data, mailbox=mailbox)
            typer.echo(f"hits: {counts['added']} added, {counts['known']} known")
            return
        texts = [t.read_text(encoding="utf-8") for t in text or []]
        path, written = store.save_message(data, texts)
    except (store.StoreError, ValueError, OSError) as e:
        raise _fail(e) from None
    typer.echo(f"{'Wrote' if written else 'Unchanged'} {path}")


@app.command()
def render(
    message: Annotated[
        Path, typer.Argument(help="Message JSON saved from read_resource.")
    ],
    out: Annotated[
        Path, typer.Option(help="Directory to write the .docx into.")
    ] = Path("."),
    surname: Annotated[
        str | None,
        typer.Option(help="Surname for the file name (default: sender's last name)."),
    ] = None,
    text: Annotated[
        Path | None,
        typer.Option(help="Attachment text to use in place of the message body."),
    ] = None,
    label: Annotated[
        str | None,
        typer.Option(
            help="Label for the file (Message, Letter, Report, ...); "
            "default: render_label in [tool.outlooks], else Message."
        ),
    ] = None,
    stage: Annotated[
        str | None,
        typer.Option(help="Stage (e.g. Initial) for a non-standalone label."),
    ] = None,
) -> None:
    """Transcribe a message to its ``{Surname} - {Label}.docx``; never overwrite."""
    import json

    from outlooks.render import render as run

    try:
        data = json.loads(message.read_text(encoding="utf-8"))
        body = text.read_text(encoding="utf-8") if text else None
        path = run(data, out, surname=surname, text=body, label=label, stage=stage)
    # KeyError: a JSON file that isn't a full read_resource message (e.g. a
    # search hit, which carries no body/sender) must report the missing field,
    # not crash with a traceback.
    except (ValueError, OSError, KeyError) as e:
        raise _fail(e) from None
    typer.echo(f"Wrote {path}")


@app.command()
def split(
    name: Annotated[str, typer.Argument(help="The lookup's name (page-file prefix).")],
    match: Annotated[
        list[str],
        typer.Option(help="A term a hit must contain (repeatable, case-insensitive)."),
    ],
    since: Annotated[
        str | None, typer.Option(help="Keep hits received on or after YYYY-MM-DD.")
    ] = None,
    match_summary: Annotated[
        bool,
        typer.Option(help="Also match the hit's summary (people written about)."),
    ] = True,
    batches: Annotated[
        Path | None,
        typer.Option(help="Write the to-read hits two per {name}-batch-NN.txt here."),
    ] = None,
) -> None:
    """Split a lookup's hits into archived (timeline written) and to-read."""
    from outlooks import lookup

    result = lookup.split(
        name, match, since=since, match_summary=match_summary, batches=batches
    )
    to_read = {nn for nn, _ in result.to_read}
    for nn, h in sorted([*result.known, *result.to_read], key=lambda x: x[0]):
        state = "READ " if nn in to_read else "known"
        typer.echo(
            f"{nn} {state} {h['receivedDateTime']} {h['sender']} | "
            f"{(h.get('subject') or '')[:50]}"
        )
        if nn in to_read:
            typer.echo(f"     {h['uri']}")
    for path in result.batches:
        typer.echo(f"wrote {path}")
    typer.echo(
        f"{result.total} hits matched from {result.pages} page files: "
        f"{len(result.known)} archived, {len(result.to_read)} to read"
    )


@app.command()
def check(
    name: Annotated[str, typer.Argument(help="The lookup's name.")],
) -> None:
    """Check a lookup's timeline files against the archive; exit 1 on any finding."""
    from outlooks import config, lookup

    rows = lookup.check(name)
    settings = config.settings()
    show_automated = bool(settings.system_senders or settings.notice_senders)
    for r in rows:
        automated = f" automated={r.automated}" if show_automated else ""
        typer.echo(
            f"{r.nn} {r.received or '-'} {r.day or '-'} {'ok' if r.ok else 'BAD'} "
            f"{r.direction:3}{automated} txt={r.texts} {r.subject[:60]}"
        )
        if r.finding:
            typer.echo(f"   {r.finding}")
    if not rows:
        typer.echo(f"no {name}-NN.timeline.json files in {config.scratch_dir()}")
    raise typer.Exit(0 if rows and all(r.ok for r in rows) else 1)


@app.command("lookup-reset")
def lookup_reset(
    name: Annotated[str, typer.Argument(help="The lookup's name.")],
) -> None:
    """Move a lookup's page and timeline files aside before a repeat lookup."""
    from outlooks import config, lookup

    folder, moved = lookup.reset(name)
    for path in moved:
        typer.echo(f"moved {path}")
    if moved:
        typer.echo(f"{len(moved)} files of {name} moved to {folder}")
    else:
        typer.echo(f"no files of {name} in {config.scratch_dir()}")


@app.command()
def worklist(
    after: Annotated[str, typer.Option(help="First local date, YYYY-MM-DD.")],
    before: Annotated[str, typer.Option(help="Local date after the last, exclusive.")],
    out: Annotated[Path, typer.Option(help="Directory for the batch-NN.txt files.")],
    per: Annotated[int, typer.Option(help="Messages per batch file.")] = 10,
    name: Annotated[str, typer.Option(help="Line-name prefix.")] = "msg",
) -> None:
    """Reader worklists for a full read of a range (window mode's bulk read)."""
    from outlooks import worklist as wl
    from outlooks.detail import printable

    try:
        result = wl.read_worklist(after, before, out, per=per, name=name)
    except wl.WorklistError as e:
        raise _fail(e) from None
    typer.echo(
        f"{result.listed} messages listed by window captures, "
        f"{len(result.todo)} to read"
    )
    typer.echo(f"{len(result.batches)} batch files in {out}")
    if result.mass_copies:
        typer.echo(f"{result.mass_copies} mass-send copies skipped (mass-sends.csv)")
    if result.orphans:
        typer.echo(
            f"{result.orphans} archived hits in range that no window capture lists"
        )
    for hit in result.todo:
        subject = printable((hit.get("subject") or "")[:70])
        typer.echo(f"{hit['receivedDateTime']} {subject}")


@app.command()
def uri(
    worklist: Annotated[Path, typer.Argument(help="A batch file of NAME <uri> lines.")],
    name: Annotated[str, typer.Argument(help="The NAME of one line.")],
) -> None:
    """Print one worklist line's uri, for a reader to pass on verbatim."""
    from outlooks import worklist as wl

    try:
        typer.echo(wl.line_uri(worklist, name))
    except wl.WorklistError as e:
        raise _fail(e) from None


@app.command()
def totals(
    prefixes: Annotated[
        list[str] | None,
        typer.Argument(help="afterDateTime prefixes (2023, 2021-1); default all."),
    ] = None,
    check_range: Annotated[
        tuple[str, str] | None,
        typer.Option(
            "--check",
            metavar="AFTER BEFORE",
            help="Run the item-id proof over this range instead.",
        ),
    ] = None,
) -> None:
    """Window sizes from the captures, or the item-id proof for a range."""
    from outlooks import config
    from outlooks.capture import load_captures
    from outlooks.sizing import id_check, window_sizes
    from outlooks.timestamps import fmt_ts, parse_ts

    box = _mailbox(None)
    captures, _ = load_captures(sorted(config.captured_dir().glob("*.json")))
    if check_range:
        try:
            after, before = (parse_ts(t) for t in check_range)
        except ValueError as e:
            raise _fail(e) from None
        result = id_check(captures, box, after, before)
        baseline = "?" if result.baseline is None else str(result.baseline)
        typer.echo(
            f"range {fmt_ts(after)} {fmt_ts(before)} baseline {baseline} "
            f"ids {result.ids} messages {result.messages} windows {result.windows}"
        )
        if result.baseline is None:
            typer.echo("no capture of the whole range: probe it with limit 1 first")
        else:
            typer.echo("ok" if result.ok else "mismatch")
        raise typer.Exit(0 if result.ok else 1)
    sizes = window_sizes(captures, box)
    wanted = tuple(prefixes or ()) or ("",)
    # Open-ended windows sort after the bounded ones that start with them.
    for (after, before), total in sorted(
        sizes.items(), key=lambda item: (item[0][0], item[0][1] is None, item[0][1])
    ):
        if fmt_ts(after).startswith(wanted):
            typer.echo(f"{fmt_ts(after)} {fmt_ts(before) if before else '-'} {total}")


@app.command()
def audit(
    prefix: Annotated[
        str, typer.Argument(help="receivedDateTime prefix (2025, 2024-03).")
    ],
    sweep: Annotated[
        Path | None,
        typer.Option(help="Write the never-attempted attachments as a worklist."),
    ] = None,
) -> None:
    """Attachment-text audit for the archived messages of a period."""
    from outlooks import worklist as wl
    from outlooks.detail import printable

    result = wl.audit(prefix)
    typer.echo(str(dict(result.counts)))
    typer.echo(f"missing by type: {dict(result.missing)}")
    typer.echo(f"binary (no text to read) by type: {dict(result.binary)}")
    for line in result.listed:
        typer.echo(f"  MISSING {line}")
    typer.echo(f"never attempted: {len(result.untried)}")
    for name, ctype, _ in result.untried:
        typer.echo(f"  UNTRIED {name} {printable(ctype)}")
    if sweep:
        sweep.write_text(
            "".join(f"att-{name} {uri}\n" for name, _, uri in result.untried),
            encoding="utf-8",
        )
    typer.echo(f"text in an image slot: {result.image_slots or 'none'}")
    typer.echo(f"unparseable: {result.bad or 'none'}")


@app.command("hash")
def hash_(
    message_id: Annotated[str, typer.Argument(help="An internetMessageId.")],
) -> None:
    """The archive file stem for a message: ``messages/{hash}.json``."""
    from outlooks import store

    typer.echo(store.id_hash(message_id))


@app.command()
def hook(
    apply: Annotated[
        bool, typer.Option("--apply", help="Write the script and settings entry.")
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", help="Replace a script that differs.")
    ] = False,
) -> None:
    """Check (or with --apply, wire) the PostToolUse capture hook in this repo."""
    from pkgskills import find_repo_root

    from outlooks import hook as hk

    root = find_repo_root(Path.cwd(), harnesses=HOST.harnesses)
    try:
        if apply:
            done = hk.apply(root, force=force, start=Path.cwd())
            for line in done or ["nothing to do"]:
                typer.echo(line)
        now = hk.status(root, Path.cwd())
    except ValueError as e:
        typer.echo(f"settings do not parse: {e}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"script    {now.script:8} {hk.SCRIPT_PATH}")
    typer.echo(f"settings  {now.settings:8} {hk.SETTINGS_PATH}")
    for line in dict.fromkeys(f"{d.file}: {d.removal}" for d in now.duplicates):
        typer.echo(f"settings  {'duplicate':8} {line}")
    if now.advice:
        typer.echo(now.advice)
    raise typer.Exit(0 if now.ok else 1)


def _bare(value: object) -> str:
    """A setting as a script reads it: empty when unset, a list one entry a line."""
    if value is None:
        return ""
    if isinstance(value, tuple):
        return "\n".join(str(entry) for entry in value)
    return str(getattr(value, "key", value))  # a ZoneInfo prints as its name


@app.command("config")
def config_(
    key: Annotated[
        str | None,
        typer.Argument(help="Print this one setting's bare value: empty when unset."),
    ] = None,
) -> None:
    """Print the effective settings and where each came from."""
    from outlooks import config

    s = config.settings()
    if key is not None:
        if key not in config.KEYS:
            names = ", ".join(config.KEYS)
            typer.echo(f"no setting named {key}; one of: {names}", err=True)
            raise typer.Exit(2)
        typer.echo(_bare(getattr(s, key)))
        return
    typer.echo(f"table: {s.source or '(none: defaults)'}")
    for name, value, origin in config.describe():
        typer.echo(f"{name:15} {value}  [{origin}]")


@app.command()
def doctor() -> None:
    """Check that this repo is wired correctly (read-only); exit 1 on any failure."""
    from outlooks import doctor as dr

    results = dr.run()
    for r in results:
        typer.echo(f"{r.check:20} {'ok' if r.ok else 'FAIL':5} {r.note}")
    failed = sum(1 for r in results if not r.ok)
    typer.echo(f"{len(results)} checks, {failed} failed")
    raise typer.Exit(1 if failed else 0)


windows_app = typer.Typer(
    help="Plan a window backfill: size, split, and page a fixed range.",
    no_args_is_help=True,
)
app.add_typer(windows_app, name="windows")


def _state_dir() -> Path:
    from outlooks import config

    return config.scratch_dir() / "windows"


def _plan(folder: Path) -> Plan:
    from outlooks import window_plan as wp

    try:
        return wp.load(folder)
    except wp.PlanError as e:
        raise _fail(e) from None


@windows_app.command("init")
def windows_init(
    after: Annotated[str, typer.Argument(help="YYYY-MM-DD or a full timestamp.")],
    before: Annotated[
        str | None, typer.Argument(help="Default: now (UTC, to the second).")
    ] = None,
) -> None:
    """Start a plan over a fixed range; print the range probe and the month pieces."""
    from datetime import UTC, datetime

    from outlooks import window_plan as wp
    from outlooks.timestamps import fmt_ts

    folder = _state_dir()
    if (folder / "windows.json").exists():
        raise _fail("windows.json already exists; remove it to start over")
    now = datetime.now(UTC).replace(microsecond=0)
    try:
        lo = wp.parse_bound(after)
        hi = wp.parse_bound(before) if before else now
        plan = wp.init(_mailbox(None), lo, hi)
    except wp.PlanError as e:
        raise _fail(e) from None
    wp.save(plan, folder)
    typer.echo(f"range {fmt_ts(plan.after)} {fmt_ts(plan.before)}")
    for piece in plan.pieces:
        typer.echo(f"{fmt_ts(piece.after)} {fmt_ts(piece.before)}")


@windows_app.command("fill")
def windows_fill() -> None:
    """Apply the sizes the captures carry; list the pieces still unsized."""
    from outlooks import config
    from outlooks import window_plan as wp
    from outlooks.capture import load_captures
    from outlooks.sizing import window_sizes
    from outlooks.timestamps import fmt_ts

    folder = _state_dir()
    plan = _plan(folder)
    captures, _ = load_captures(sorted(config.captured_dir().glob("*.json")))
    wp.fill(plan, window_sizes(captures, _mailbox(None)))
    wp.save(plan, folder)
    total = "?" if plan.total is None else str(plan.total)
    typer.echo(f"range {fmt_ts(plan.after)} {fmt_ts(plan.before)} {total}")
    known = [p.total for p in plan.pieces if p.total is not None]
    unknown = [p for p in plan.pieces if p.total is None]
    over = sum(1 for n in known if n > wp.LIMIT)
    typer.echo(
        f"pieces {len(plan.pieces)} sum {sum(known)} "
        f"unknown {len(unknown)} over-LIMIT {over}"
    )
    for piece in unknown:
        typer.echo(f"{fmt_ts(piece.after)} {fmt_ts(piece.before)}")


@windows_app.command("split")
def windows_split() -> None:
    """Split every piece over the limit; print the new pieces to size."""
    from outlooks import window_plan as wp
    from outlooks.timestamps import fmt_ts

    folder = _state_dir()
    plan = _plan(folder)
    new, unsplittable = wp.split(plan)
    wp.save(plan, folder)
    for piece in new:
        typer.echo(f"{fmt_ts(piece.after)} {fmt_ts(piece.before)}")
    for piece in unsplittable:
        typer.echo(
            f"unsplittable {fmt_ts(piece.after)} {fmt_ts(piece.before)}",
            err=True,
        )


@windows_app.command("batches")
def windows_batches() -> None:
    """Pack the uncovered pieces into pager-NN.txt files beside the plan."""
    from outlooks import coverage as cv
    from outlooks import window_plan as wp

    folder = _state_dir()
    plan = _plan(folder)
    try:
        grouped = wp.batches(plan, cv.read_rows())
    except wp.PlanError as e:
        raise _fail(e) from None
    written = wp.write_batches(grouped, folder)
    count = sum(len(g) for g in grouped)
    pages = sum(wp.pages(p) for g in grouped for p in g)
    typer.echo(f"{len(grouped)} batches, {count} windows, {pages} pages")
    for path in written:
        typer.echo(str(path))


@windows_app.command("remaining")
def windows_remaining() -> None:
    """List the pieces coverage.csv does not cover yet."""
    from outlooks import coverage as cv
    from outlooks import window_plan as wp
    from outlooks.timestamps import fmt_ts

    left = wp.remaining(_plan(_state_dir()), cv.read_rows())
    for piece in left:
        total = "?" if piece.total is None else str(piece.total)
        typer.echo(f"{fmt_ts(piece.after)} {fmt_ts(piece.before)} {total}")
    typer.echo(f"{len(left)} pieces not covered", err=True)


register(app, HOST)
