#!/usr/bin/env python3
"""Turn ONE Obsidian note into a Jekyll blog post for this site.

Run it from the root of the site repo (the `public` branch, or a branch of it):

    python3 tools/obsidian_to_post.py path/to/note.md --slug my-post
    python3 tools/obsidian_to_post.py note-ja.md --slug my-post --lang ja \
        --original-lang en --translated-by claude --date 2026-12-18

It only ever reads the file you give it (plus the images that note embeds).
It never scans the vault. Standard library only, Python 3.8+.

What it does
  * reads the note's front matter (see README, "Writing a blog post")
  * refuses to run unless the note says `publish: true` (or you pass --force)
  * deletes Obsidian comments  %% ... %%  (they would otherwise be published)
  * turns [[wikilinks]] into plain text and tells you about each one, because
    they point at notes that are not on the site
  * refuses ![[note]] embeds of other notes; copies embedded images into
    blog/images/ with the post's slug as a prefix
  * turns "> [!note] Title" callouts into blockquotes with a bold title
  * rewrites inline math $...$ as $$...$$ so kramdown cannot mangle it
    (a lone * or _, or \\ and \\{, inside $...$ would otherwise be eaten)
  * `cover: fig.png` (optional, plus `cover_alt:`) in the note's front matter
    becomes the head picture shown on the /blog/ card grid and in link previews
  * writes "|" inside inline math as \\vert (kramdown would otherwise turn the
    whole line into a table)
  * removes ```dataview``` / ```dataviewjs``` blocks, makes each line its own
    paragraph (as Obsidian shows it; --join-lines to turn off) and turns the
    note's # headings into ## (the post title is the page's top heading)
  * writes content/_posts/YYYY-MM-DD-<slug>.md  (a Japanese post gets -ja)
"""

import argparse
import datetime as dt
import json
import re
import shutil
import sys
from pathlib import Path

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
LANGS = ("en", "ja")


# --------------------------------------------------------------------------
# front matter (small YAML subset: key: value, [a, b] lists, "- a" lists)
# --------------------------------------------------------------------------

def _scalar(v):
    v = v.strip()
    if not v:
        return ""
    if v[0] in "\"'" and v[-1] == v[0] and len(v) >= 2:
        if v[0] == '"':
            try:
                return json.loads(v)
            except ValueError:
                pass
        return v[1:-1]
    if v.lower() in ("null", "~"):
        return ""
    if v.lower() in ("true", "yes"):
        return True
    if v.lower() in ("false", "no"):
        return False
    return v


def _split_flow(inner):
    out, cur, quote = [], "", None
    for ch in inner:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            cur += ch
        elif ch == ",":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return [_scalar(x) for x in out if x.strip()]


def parse_note(text):
    """Return (meta dict, body string)."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    m = re.match(r"---\n(.*?)\n---[ \t]*(?:\n|$)", text, re.S)
    if not m:
        return {}, text
    meta, key = {}, None
    for line in m.group(1).split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s+-\s+(.*)$", line)
        if item and key is not None:
            if not isinstance(meta.get(key), list):
                meta[key] = []
            meta[key].append(_scalar(item.group(1)))
            continue
        kv = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not kv:
            continue
        key, val = kv.group(1), kv.group(2).strip()
        if val.startswith("[") and val.endswith("]"):
            meta[key] = _split_flow(val[1:-1])
        elif val == "":
            meta[key] = []  # probably a "- item" list on the next lines
        else:
            meta[key] = _scalar(val)
    return meta, text[m.end():]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def detect_lang(text):
    letters = re.findall(r"[A-Za-z\u3040-\u30ff\u3400-\u9fff]", text)
    if not letters:
        return "en"
    cjk = [c for c in letters if ord(c) > 0x3000]
    return "ja" if len(cjk) / len(letters) > 0.3 else "en"


def slugify(s):
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s


def norm_tags(raw):
    if isinstance(raw, str):
        raw = [t for t in re.split(r"[,\s]+", raw) if t]
    tags = []
    for t in raw or []:
        t = str(t).strip().lstrip("#").replace(" ", "-")
        if t and t not in tags:
            tags.append(t)
    return tags


def yaml_str(s):
    # JSON strings are valid YAML double-quoted strings.
    return json.dumps(s, ensure_ascii=False)


def fix_date(s):
    if isinstance(s, dt.date):
        return s.isoformat()
    s = str(s).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        raise SystemExit("error: date must look like 2026-12-18, got %r" % s)
    dt.date.fromisoformat(s)  # raises on e.g. 2026-13-40
    return s


# --------------------------------------------------------------------------
# body conversion
# --------------------------------------------------------------------------

FENCE_RE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.S | re.M)
INLINE_CODE_RE = re.compile(r"(`+)(?!`).+?(?<!`)\1(?!`)", re.S)


def split_code(body):
    """Yield (is_code, text) pieces; fenced and inline code are untouched."""
    pieces, pos = [], 0
    for m in FENCE_RE.finditer(body):
        pieces.append((False, body[pos:m.start()]))
        pieces.append((True, m.group(0)))
        pos = m.end()
    pieces.append((False, body[pos:]))
    out = []
    for is_code, txt in pieces:
        if is_code:
            out.append((True, txt))
            continue
        p = 0
        for m in INLINE_CODE_RE.finditer(txt):
            out.append((False, txt[p:m.start()]))
            out.append((True, m.group(0)))
            p = m.end()
        out.append((False, txt[p:]))
    return out


DISPLAY_RE = re.compile(r"(?<!\\)\$\$(.+?)(?<!\\)\$\$", re.S)
INLINE_RE = re.compile(r"(?<![\\$A-Za-z0-9_])\$(?=[^\s$])([^$\n]+?)(?<=[^\s\\$])\$(?![\d$])")


def convert_math(txt, warnings):
    stash = []

    def hold_display(m):
        stash.append(m.group(1).strip("\n").strip())
        return "\x00D%d\x00" % (len(stash) - 1)

    txt = DISPLAY_RE.sub(hold_display, txt)

    def inline(m):
        # kramdown splits any line containing "|" into table cells, even
        # inside math, so pipes in inline formulas become \vert / \Vert.
        tex = m.group(1).replace("\\|", "\\Vert ")
        tex = re.sub(r"(?<!\\)\|", r"\\vert ", tex)
        return "$$" + tex + "$$"

    txt = INLINE_RE.sub(inline, txt)

    def restore(m):
        return "\n\n$$\n" + stash[int(m.group(1))] + "\n$$\n\n"

    txt = re.sub(r"\x00D(\d+)\x00", restore, txt)
    return txt


def convert_text(txt, ctx):
    w = ctx["warnings"]

    # Obsidian comments: never published.
    txt = re.sub(r"%%.*?%%", "", txt, flags=re.S)

    # Image embeds ![[file.png|300]] and ![alt](local/path.png).
    def embed(m):
        target, _, size = m.group(1).partition("|")
        target = target.split("#")[0].strip()
        if Path(target).suffix.lower() in IMAGE_EXT:
            url = ctx["image"](target)
            ial = ('{: width="%s" style="max-width:100%%; height:auto;"}' % size.strip()
                   if size.strip().isdigit() else "")
            return "![](%s)%s" % (url, ial) if url else ""
        ctx["errors"].append(
            "embed of another note ![[%s]] - its text would be published; "
            "paste what you want into this note instead" % target)
        return ""

    txt = re.sub(r"!\[\[([^\]\n]+)\]\]", embed, txt)

    def md_img(m):
        alt, path = m.group(1), m.group(2)
        if re.match(r"^[a-z]+://|^/", path):
            return m.group(0)
        url = ctx["image"](path.replace("%20", " "))
        return "![%s](%s)" % (alt, url) if url else ""

    txt = re.sub(r"!\[([^\]\n]*)\]\(([^)\n]+)\)", md_img, txt)

    # [[target|alias]] -> alias, [[target#h]] -> target, [[target]] -> target
    def wiki(m):
        inner = m.group(1)
        target, _, alias = inner.partition("|")
        shown = alias.strip() or target.split("#")[0].strip() or target.strip()
        w.append("wikilink [[%s]] became plain text %r (the target note is "
                 "not on the site; edit if you want a real link)" % (inner, shown))
        return shown

    txt = re.sub(r"\[\[([^\]\n]+)\]\]", wiki, txt)

    # Callouts.
    def callout(m):
        kind, title = m.group(1), m.group(2).strip()
        title = title or kind.capitalize()
        return "> **%s**" % title

    txt = re.sub(r"^>[ \t]*\[!(\w+)\][+-]?[ \t]*(.*)$", callout, txt, flags=re.M)

    # ==highlight==
    txt = re.sub(r"==(?=\S)([^=\n]+?)(?<=\S)==", r"<mark>\1</mark>", txt)

    return convert_math(txt, w)


PLUGIN_FENCE_RE = re.compile(r"^(```|~~~)[ \t]*(dataview|dataviewjs|query|tasks|base)\b.*?^\1[ \t]*$\n?",
                             re.S | re.M | re.I)
BLOCK_START_RE = re.compile(r"^\s*(\||>|[-*+] |\d+[.)] |#|<|\{:|```|~~~|\$\$)")


def obsidian_lines(body):
    """Obsidian shows every line break; kramdown joins lines into one
    paragraph. Turn each plain text line into its own paragraph, leaving
    tables, lists, quotes, headings, code and display math alone. Also make
    sure every heading has a blank line before it."""
    out, in_math, in_code = [], False, False
    lines = body.split("\n")
    for i, line in enumerate(lines):
        st = line.strip()
        if not in_math and re.match(r"^(```|~~~)", st):
            in_code = not in_code
        elif not in_code and st == "$$":
            in_math = not in_math
        if (not in_code and not in_math and st.startswith("#") and out
                and out[-1].strip() != ""):
            out.append("")
        out.append(line)
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if (in_code or in_math or not st or not nxt
                or BLOCK_START_RE.match(line) or BLOCK_START_RE.match(nxt)
                or line.endswith("  ")):
            continue
        out.append("")
    return "\n".join(out)


def shift_headings(body):
    """The page title is already the <h1>, so the note's top headings
    become <h2>."""
    levels = [len(m.group(1)) for m in re.finditer(r"^(#{1,6})\s", body, re.M)]
    if not levels or min(levels) >= 2:
        return body
    return re.sub(r"^(#{1,5})(\s)", lambda m: "#" * (len(m.group(1)) + 1) + m.group(2), body, flags=re.M)


def convert_body(body, ctx):
    def drop(m):
        ctx["warnings"].append("removed a ```%s``` block (Obsidian plugin code "
                               "would show as raw code on the site)" % m.group(2))
        return ""
    body = PLUGIN_FENCE_RE.sub(drop, body)
    out = []
    for is_code, piece in split_code(body):
        out.append(piece if is_code else convert_text(piece, ctx))
    body = "".join(out)
    body = re.sub(r"\n{3,}", "\n\n", body)
    if ctx.get("line_breaks", True):
        body = obsidian_lines(body)
    body = shift_headings(body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip() + "\n"
    return body


def lint(body, warnings):
    plain = "".join(p for c, p in split_code(body) if not c)
    stripped = re.sub(r"\$\$.*?\$\$", "", plain, flags=re.S)
    if stripped.count("$") - stripped.count("\\$") > 0:
        warnings.append("a stray '$' is left in the text (unclosed formula, or a "
                        "price - write prices as \\$5)")
    for line in plain.split("\n"):
        if re.fullmatch(r"\s*\$\$[^$]+\$\$\s*", line) and line.strip() != "$$":
            warnings.append("line %r is only one formula; kramdown shows a "
                            "paragraph like that as display math" % line.strip()[:50])
    for token in ("[[", "%%", "![["):
        if token in plain:
            warnings.append("leftover %r in the text" % token)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("note", help="the one Obsidian note to convert")
    ap.add_argument("--repo", default=".", help="site repo root (default: current dir)")
    ap.add_argument("--slug", help="ASCII slug for the URL, e.g. terminals-pointwise")
    ap.add_argument("--date", help="YYYY-MM-DD (default: today)")
    ap.add_argument("--lang", choices=LANGS, help="language of this note (default: detected)")
    ap.add_argument("--original-lang", choices=LANGS,
                    help="language it was first written in (default: same as --lang)")
    ap.add_argument("--translated-by", help="e.g. claude; only meaningful for a translation")
    ap.add_argument("--ref", help="key shared by the EN and JA versions (default: the slug)")
    ap.add_argument("--attachments", help="folder holding the note's images "
                    "(default: the note's own folder, then its 'attachments' subfolder)")
    ap.add_argument("--force", action="store_true", help="ignore the publish: true check")
    ap.add_argument("--overwrite", action="store_true", help="replace an existing post file")
    ap.add_argument("--join-lines", action="store_true",
                    help="keep Markdown's rule that single line breaks join into one paragraph "
                         "(default: each line is its own paragraph, as Obsidian shows it)")
    ap.add_argument("--dry-run", action="store_true", help="print the result, write nothing")
    a = ap.parse_args(argv)

    note = Path(a.note).expanduser()
    if not note.is_file():
        raise SystemExit("error: no such file: %s" % note)
    meta, body = parse_note(note.read_text(encoding="utf-8"))

    if meta.get("publish") is not True and not a.force:
        raise SystemExit("error: this note does not say 'publish: true' in its "
                         "front matter, so it is treated as private. Add it, or "
                         "pass --force.")

    title = str(meta.get("title") or note.stem).strip()
    lang = a.lang or meta.get("lang") or detect_lang(body)
    orig = a.original_lang or meta.get("original_lang") or lang
    for name, val in (("lang", lang), ("original_lang", orig)):
        if val not in LANGS:
            raise SystemExit("error: %s must be en or ja, got %r" % (name, val))
    translated_by = a.translated_by or meta.get("translated_by") or ""
    if lang == orig:
        translated_by = ""

    explicit_slug = a.slug or meta.get("slug")
    if not explicit_slug and re.search(r"[^\x00-\x7f]", title):
        raise SystemExit("error: the title is not plain ASCII, so I cannot make "
                         "a URL slug from it. Pass --slug my-post-title.")
    slug = str(explicit_slug or slugify(title)).strip()
    if slug.endswith("-ja") and lang == "ja":
        base = slug[:-3]
    else:
        base = slug
    if not SLUG_RE.match(base):
        raise SystemExit("error: need an ASCII slug like my-post-title (got %r). "
                         "Pass --slug." % slug)
    file_slug = base + "-ja" if lang == "ja" else base
    ref = str(a.ref or meta.get("ref") or base)
    if not SLUG_RE.match(ref):
        raise SystemExit("error: ref must be an ASCII slug, got %r" % ref)

    date = fix_date(a.date or meta.get("date") or dt.date.today())
    updated = fix_date(meta["updated"]) if meta.get("updated") else ""
    summary = str(meta.get("summary") or "").strip()
    tags = norm_tags(meta.get("tags"))

    repo = Path(a.repo).expanduser()
    posts_dir = repo / "content" / "_posts"
    images_dir = repo / "blog" / "images"
    if not a.dry_run and not posts_dir.is_dir():
        raise SystemExit("error: %s not found - run this from the site repo root "
                         "or pass --repo" % posts_dir)

    warnings, errors, copies = [], [], []
    search = [Path(a.attachments).expanduser()] if a.attachments else \
        [note.parent, note.parent / "attachments", note.parent.parent / "attachments"]

    def image(rel):
        src = None
        for d in search:
            cand = (d / rel)
            if cand.is_file():
                src = cand
                break
        if src is None:
            errors.append("image not found: %s (use --attachments DIR)" % rel)
            return None
        name = file_slug + "-" + re.sub(r"[^A-Za-z0-9._-]+", "-", src.name).strip("-")
        copies.append((src, images_dir / name))
        return "/blog/images/" + name

    ctx = {"warnings": warnings, "errors": errors, "image": image,
           "line_breaks": not a.join_lines}
    new_body = convert_body(body, ctx)
    cover = ""
    if meta.get("cover"):
        raw = str(meta["cover"]).strip()
        raw = re.sub(r"^!?\[\[|\]\]$", "", raw).split("|")[0].strip()
        if Path(raw).suffix.lower() not in IMAGE_EXT:
            errors.append("cover must be an image file name, got %r" % raw)
        else:
            cover = image(raw) or ""
    cover_alt = str(meta.get("cover_alt") or "").strip()
    lint(new_body, warnings)

    if not summary:
        warnings.append("no 'summary:' in the note - the blog list will show "
                        "no description. Add one plain-text line (no math).")
    if lang != orig and not (meta.get("ref") or a.ref or explicit_slug):
        warnings.append("this is a translation: pass --ref <slug of the original> "
                        "if the original's slug differs from %r" % ref)

    fm = ["---", "layout: post", "title: " + yaml_str(title), "date: " + date,
          "lang: " + lang, "original_lang: " + orig]
    if translated_by:
        fm.append("translated_by: " + translated_by)
    fm.append("ref: " + ref)
    if summary:
        fm.append("summary: " + yaml_str(summary))
    if cover:
        fm.append("cover: " + cover)
        fm.append("cover_alt: " + yaml_str(cover_alt or title))
    if tags:
        fm.append("tags: [" + ", ".join(tags) + "]")
    if updated:
        fm.append("updated: " + updated)
    fm.append("---")
    result = "\n".join(fm) + "\n\n" + new_body

    out_path = posts_dir / ("%s-%s.md" % (date, file_slug))

    for e in errors:
        print("ERROR:", e, file=sys.stderr)
    for x in warnings:
        print("warning:", x, file=sys.stderr)
    if errors:
        raise SystemExit(2)

    if a.dry_run:
        print("# would write", out_path)
        for src, dst in copies:
            print("# would copy", src, "->", dst)
        print(result)
        return 0
    if out_path.exists() and not a.overwrite:
        raise SystemExit("error: %s already exists (use --overwrite)" % out_path)
    out_path.write_text(result, encoding="utf-8")
    if copies:
        images_dir.mkdir(parents=True, exist_ok=True)
        for src, dst in copies:
            shutil.copyfile(src, dst)
    print("wrote", out_path)
    for _, dst in copies:
        print("wrote", dst)
    print("URL will be /blog/%s/%s/%s/%s/" % (date[:4], date[5:7], date[8:], file_slug))
    return 0


if __name__ == "__main__":
    sys.exit(main())
