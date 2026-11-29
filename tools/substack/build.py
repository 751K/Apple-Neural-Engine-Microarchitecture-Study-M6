#!/usr/bin/env python3
"""
Render substack/{zh,en}/part{1,2,3}.md into Substack-ready HTML files:
  - Substack does not support native Markdown tables, so every Markdown table is
    rendered via headless Chrome into a 2x PNG under substack/{zh,en}/img/t{part}-{idx}.png
  - Outputs two HTML variants per part:
      * substack/{zh,en}/preview/part{1,2,3}.html (local image paths for quick offline review)
      * substack/{zh,en}/paste/part{1,2,3}.html   (GitHub raw URLs + one-click Copy Body button
                                                   for pasting directly into Substack's editor)
Usage:
  python3 tools/substack/build.py [--lang zh|en|all] [--no-tables]
"""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import tempfile

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..'))
RAW = 'https://raw.githubusercontent.com/751K/Apple-Neural-Engine-Microarchitecture-Study-M6/main'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
WIDTH = 728          # Substack article body width (CSS px)
MAXW = 980           # Max table width before wrapping cells
SCALE = 2            # 2x Retina PNG for table screenshots

ap = argparse.ArgumentParser()
ap.add_argument('--lang', default='all', choices=('zh', 'en', 'all'))
ap.add_argument('--no-tables', action='store_true', help='Skip re-rendering table PNGs')
args = ap.parse_args()

langs = ('zh', 'en') if args.lang == 'all' else (args.lang,)

TCSS = f'''
html, body {{ margin: 0; background: #fff; }}
.wrap {{ display: inline-block; padding: 6px; max-width: {MAXW}px; box-sizing: border-box; }}
table {{ border-collapse: collapse; font: 14px/1.5 -apple-system, "PingFang SC", "Helvetica Neue", sans-serif; color: #222; min-width: {WIDTH - 12}px; }}
th, td {{ border-top: 1px solid #ddd; border-bottom: 1px solid #ddd; padding: 6px 10px; text-align: left; vertical-align: top; }}
th {{ font-weight: 600; background: #f3f5f8; border-top: 2px solid #555; border-bottom: 1px solid #555; }}
tr:last-child td {{ border-bottom: 2px solid #555; }}
code {{ font-family: Menlo, Consolas, monospace; font-size: 12.5px; }}
a {{ color: #2a5db0; text-decoration: none; }}
'''


def render_inline(text: str) -> str:
    """Convert inline Markdown (code spans, images, links, bold, italic) to HTML."""
    tokens = []

    def stash(html_fragment: str) -> str:
        idx = len(tokens)
        tokens.append(html_fragment)
        return f'\x00TOK{idx}\x00'

    # 1. Inline code `...`
    def repl_code(m):
        return stash(f'<code>{html.escape(m.group(1))}</code>')

    text = re.sub(r'`([^`]+)`', repl_code, text)

    # 2. Images ![alt](src)
    def repl_img(m):
        alt = html.escape(m.group(1))
        src = html.escape(m.group(2))
        return stash(f'<img src="{src}" alt="{alt}">')

    text = re.sub(r'!\[([^\]]*)\]\(([^)]+)\)', repl_img, text)

    # 3. Links [label](href) and autolinks <https://...>
    def repl_link(m):
        label = render_inline(m.group(1))
        href = html.escape(m.group(2))
        return stash(f'<a href="{href}">{label}</a>')

    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', repl_link, text)

    def repl_autolink(m):
        url = html.escape(m.group(1))
        return stash(f'<a href="{url}">{url}</a>')

    text = re.sub(r'<(https?://[^>]+)>', repl_autolink, text)

    # Escape remaining HTML special chars (except already-valid entities or tags if any)
    text = html.escape(text, quote=False)

    # 4. Bold **...**
    text = re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', text)

    # 5. Italic *...*
    text = re.sub(r'(?<!\*)\*([^*]+)\*(?!\*)', r'<em>\1</em>', text)

    # Restore stashed tokens
    for idx, frag in enumerate(tokens):
        text = text.replace(f'\x00TOK{idx}\x00', frag)
    return text


def split_table_row(line: str) -> list[str]:
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|'):
        s = s[:-1]
    return [c.strip() for c in s.split('|')]


def md_to_html(md_text: str) -> str:
    """Convert our Markdown subset (headings, hr, fenced code, tables, lists, paragraphs) to HTML."""
    lines = md_text.split('\n')
    out = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # Blank line
        if not stripped:
            i += 1
            continue

        # Horizontal rule
        if re.match(r'^---+\s*$', stripped):
            out.append('<hr>')
            i += 1
            continue

        # Headings
        hm = re.match(r'^(#{1,6})\s+(.*)$', stripped)
        if hm:
            level = len(hm.group(1))
            out.append(f'<h{level}>{render_inline(hm.group(2).strip())}</h{level}>')
            i += 1
            continue

        # Fenced code block
        if stripped.startswith('```'):
            code_lines = []
            i += 1
            while i < n and not lines[i].strip().startswith('```'):
                code_lines.append(lines[i])
                i += 1
            i += 1  # skip closing ```
            out.append(f'<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>')
            continue

        # Markdown Table
        if stripped.startswith('|') and i + 1 < n and re.match(r'^\|\s*[:\-| ]+\|\s*$', lines[i + 1].strip()):
            headers = split_table_row(lines[i])
            i += 2  # skip header + separator
            rows = []
            while i < n and lines[i].strip().startswith('|'):
                rows.append(split_table_row(lines[i]))
                i += 1
            th_html = ''.join(f'<th>{render_inline(c)}</th>' for c in headers)
            trs_html = []
            for r in rows:
                tds = ''.join(f'<td>{render_inline(c)}</td>' for c in r)
                trs_html.append(f'<tr>{tds}</tr>')
            out.append(
                f'<table><thead><tr>{th_html}</tr></thead>'
                f'<tbody>{"".join(trs_html)}</tbody></table>'
            )
            continue

        # Unordered list (* or -)
        if re.match(r'^[*+-]\s+', stripped):
            items = []
            while i < n and re.match(r'^\s*[*+-]\s+', lines[i]):
                item_text = re.sub(r'^\s*[*+-]\s+', '', lines[i]).strip()
                i += 1
                # Collect continuation lines if indented
                while i < n and lines[i].strip() and not re.match(r'^\s*([*+-]|\d+\.)\s+|^(#{1,6}\s|---|```|\|)', lines[i]):
                    if lines[i].startswith('  '):
                        item_text += ' ' + lines[i].strip()
                        i += 1
                    else:
                        break
                items.append(f'<li>{render_inline(item_text)}</li>')
            out.append(f'<ul>{"".join(items)}</ul>')
            continue

        # Ordered list (1. 2. ...)
        if re.match(r'^\d+\.\s+', stripped):
            items = []
            while i < n and re.match(r'^\s*\d+\.\s+', lines[i]):
                item_text = re.sub(r'^\s*\d+\.\s+', '', lines[i]).strip()
                i += 1
                while i < n and lines[i].strip() and not re.match(r'^\s*([*+-]|\d+\.)\s+|^(#{1,6}\s|---|```|\|)', lines[i]):
                    if lines[i].startswith('  '):
                        item_text += ' ' + lines[i].strip()
                        i += 1
                    else:
                        break
                items.append(f'<li>{render_inline(item_text)}</li>')
            out.append(f'<ol>{"".join(items)}</ol>')
            continue

        # Paragraph (collect consecutive non-special lines)
        para_lines = []
        while i < n:
            cur = lines[i].strip()
            if not cur or re.match(r'^(#{1,6}\s|---+\s*$|```|\||[*+-]\s+|\d+\.\s+)', cur):
                break
            para_lines.append(cur)
            i += 1
        out.append(f'<p>{render_inline(" ".join(para_lines))}</p>')

    return '\n'.join(out)


def build_lang(lang: str):
    zh = (lang == 'zh')
    out_dir = os.path.join(ROOT, 'substack', lang)
    os.makedirs(os.path.join(out_dir, 'preview'), exist_ok=True)
    os.makedirs(os.path.join(out_dir, 'paste'), exist_ok=True)
    img_dir = os.path.join(out_dir, 'img')
    os.makedirs(img_dir, exist_ok=True)

    table_base = f'{RAW}/substack/{lang}/img'
    tables = []  # list of (tid, tbl_html)

    for part_no in (1, 2, 3):
        md_path = os.path.join(out_dir, f'part{part_no}.md')
        src = open(md_path, encoding='utf-8').read().strip()
        lines = src.split('\n')

        # Extract top-level '# Title'
        title = lines[0].lstrip('# ').strip()
        body_md = '\n'.join(lines[1:]).strip()

        body_html = md_to_html(body_md)

        # Extract tables -> replace with <img> pointing to @TABLE@/t{part_no}-{k}.png
        t_idx = 0

        def replace_table(m):
            nonlocal t_idx
            t_idx += 1
            tbl = m.group(1)
            tid = f't{part_no}-{t_idx}'
            tables.append((tid, tbl))
            alt = f'Table {part_no}-{t_idx}' if not zh else f'表 {part_no}-{t_idx}'
            return f'<p><img src="@TABLE@/{tid}.png" alt="{alt}"></p>\n'

        body_html = re.sub(r'(<table>.*?</table>)', replace_table, body_html, flags=re.S)

        for kind in ('preview', 'paste'):
            is_preview = (kind == 'preview')
            html_out = render_page(lang, title, body_html, is_preview, table_base)
            out_path = os.path.join(out_dir, kind, f'part{part_no}.html')
            with open(out_path, 'w', encoding='utf-8') as f:
                f.write(html_out)

    print(f'[{lang}] Generated 3 HTML articles ({len(tables)} tables)')

    if args.no_tables or not tables:
        return

    render_tables(img_dir, tables, lang)


def render_page(lang: str, title: str, body: str, preview: bool, table_base: str) -> str:
    zh = (lang == 'zh')
    if preview:
        body = body.replace('@TABLE@', '../img')
        # From substack/{lang}/preview/partX.html, figs/ is at ../../../figs/
        body = re.sub(r'src="\.\./\.\./figs/', 'src="../../../figs/', body)
    else:
        body = body.replace('@TABLE@', table_base)
        # Convert relative figure paths (../../figs/...) to GitHub raw URLs
        body = re.sub(r'src="\.\./\.\./figs/', f'src="{RAW}/figs/', body)

    note = (
        '复制方法：点击右侧「一键复制正文」按钮（或从标题下方的正文开始手动选中复制），'
        '直接粘贴到 Substack 编辑器即可；文章标题与封面图请在 Substack 顶部单独填入。'
    ) if zh else (
        'How to paste: click "Copy Article Body" on the right (or select the body below the H1 title), '
        'then paste directly into the Substack editor. Enter the title and cover image separately.'
    )
    btn_text = '一键复制正文' if zh else 'Copy Article Body'
    copied_text = '已复制正文！可直接去 Substack 粘贴' if zh else 'Copied! Paste into Substack editor'

    return f'''<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>
body {{ max-width: {WIDTH}px; margin: 40px auto; font: 17px/1.75 -apple-system, "PingFang SC", "Helvetica Neue", sans-serif; color: #222; padding: 0 16px; }}
img {{ max-width: 100%; height: auto; display: block; margin: 18px auto; }}
.howto {{ background: #fff6d6; border: 1px solid #f0dc98; border-radius: 8px; padding: 10px 14px; font-size: 14px; display: flex; align-items: center; justify-content: space-between; gap: 12px; margin-bottom: 24px; }}
.copy-btn {{ background: #1f2430; color: #fff; border: none; border-radius: 6px; padding: 8px 14px; font-size: 13.5px; font-weight: 600; cursor: pointer; white-space: nowrap; }}
.copy-btn:hover {{ background: #343c4e; }}
h1 {{ font-size: 28px; line-height: 1.32; margin-bottom: 20px; }}
h2 {{ font-size: 22px; line-height: 1.38; margin-top: 36px; margin-bottom: 14px; }}
h3 {{ font-size: 18px; line-height: 1.42; margin-top: 26px; margin-bottom: 10px; }}
code {{ font-family: Menlo, Consolas, monospace; font-size: 0.88em; background: #f3f4f6; padding: 2px 5px; border-radius: 4px; }}
pre {{ background: #f4f4f4; padding: 12px; overflow-x: auto; border-radius: 6px; }}
pre code {{ background: none; padding: 0; }}
hr {{ border: none; border-top: 1px solid #e2e5ea; margin: 32px 0; }}
</style></head><body>
<div class="howto">
  <span>{note}</span>
  <button class="copy-btn" onclick="copyBody(this)">{btn_text}</button>
</div>
<h1>{html.escape(title)}</h1>
<article id="article-body">
{body}
</article>
<script>
function copyBody(btn) {{
  const el = document.getElementById('article-body');
  const range = document.createRange();
  range.selectNodeContents(el);
  const sel = window.getSelection();
  sel.removeAllRanges();
  sel.addRange(range);
  document.execCommand('copy');
  const old = btn.textContent;
  btn.textContent = {json.dumps(copied_text)};
  setTimeout(() => {{ btn.textContent = old; }}, 2500);
}}
</script>
</body></html>
'''


def render_tables(img_dir: str, tables: list, lang: str):
    tmp = tempfile.mkdtemp()
    chrome = [
        CHROME, '--headless=new', '--disable-gpu', '--hide-scrollbars', '--no-first-run',
        f'--user-data-dir={tmp}/profile'
    ]

    # Pass 1: measure bounding box of every table in one page
    probe = os.path.join(tmp, 'probe.html')
    with open(probe, 'w', encoding='utf-8') as f:
        f.write(
            f'<html><head><meta charset="utf-8">'
            f'<style>{TCSS} .wrap{{display:block;width:max-content;max-width:{MAXW}px}}</style>'
            f'</head><body>'
        )
        for tid, tbl in tables:
            f.write(f'<div class="wrap" id="{tid}">{tbl}</div>')
        f.write(
            '<pre id="out"></pre><script>'
            'const r={};document.querySelectorAll(".wrap").forEach(e=>{'
            'const b=e.getBoundingClientRect();r[e.id]=[Math.ceil(b.width),Math.ceil(b.height)]});'
            'document.getElementById("out").textContent="SIZES"+JSON.stringify(r)+"END";'
            '</script></body></html>'
        )
    dom = subprocess.run(
        chrome + [f'--window-size={WIDTH},2000', '--dump-dom', f'file://{probe}'],
        capture_output=True, text=True, timeout=120
    ).stdout
    sizes = json.loads(html.unescape(re.search(r'SIZES(.*?)END', dom).group(1)))

    # Pass 2: screenshot each table at exact dimensions
    for i, (tid, tbl) in enumerate(tables, 1):
        w, h = sizes[tid]
        w = max(w, WIDTH)
        p = os.path.join(tmp, f'{tid}.html')
        with open(p, 'w', encoding='utf-8') as f:
            f.write(
                f'<html><head><meta charset="utf-8"><style>{TCSS}</style></head>'
                f'<body><div class="wrap" style="width:{w}px">{tbl}</div></body></html>'
            )
        out_png = os.path.join(img_dir, f'{tid}.png')
        subprocess.run(
            chrome + [
                f'--window-size={w},{h}',
                f'--force-device-scale-factor={SCALE}',
                f'--screenshot={out_png}',
                f'file://{p}'
            ],
            capture_output=True, timeout=60
        )
        print(f'\r[{lang}] Rendered table {i}/{len(tables)} ({tid}.png)', end='', flush=True)
    print()
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    for l in langs:
        build_lang(l)
