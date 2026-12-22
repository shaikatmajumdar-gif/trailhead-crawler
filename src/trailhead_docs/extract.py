"""Pure-Python parsing of the raw DOM extraction + Markdown helpers."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from trailhead_docs.models import Block, Item, Link, PageContent, QuizItem
from trailhead_docs.urls import item_url, normalize_url

# Walks open Shadow DOM trees (Trailhead is built from Lightning Web Components).
EXTRACT_JS = r"""
() => {
  const SKIP = new Set(['SCRIPT','STYLE','NOSCRIPT','NAV','FOOTER','HEADER',
                        'SVG','BUTTON','TEMPLATE','IFRAME']);
  const BLOCKS = {H1:'h1',H2:'h2',H3:'h3',H4:'h4',H5:'h5',H6:'h6',P:'p',
                  LI:'li',PRE:'code',BLOCKQUOTE:'quote'};
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const BREAKS = new Set(['P','LI','DIV','BR','UL','OL','TR','TD','TH','H1','H2','H3',
                          'H4','H5','H6','PRE','BLOCKQUOTE','LABEL','LEGEND']);
  function textOf(node) {
    if (node.nodeType === 3) return node.data;
    if (node.nodeType !== 1) return '';
    const tag = node.tagName.toUpperCase();
    if (SKIP.has(tag)) return '';
    let out = '';
    if (node.shadowRoot) for (const c of node.shadowRoot.childNodes) out += textOf(c);
    for (const c of node.childNodes) out += textOf(c);
    return BREAKS.has(tag) ? ' ' + out + ' ' : out;
  }
  const text = (el) => textOf(el);
  const blocks = [], links = [], quiz = [];
  const kids = (el) => [
    ...(el.shadowRoot ? el.shadowRoot.children : []), ...el.children];

  function walkLinks(root) {
    for (const el of root.querySelectorAll('*')) {
      if (el.tagName === 'A' && el.href)
        links.push({href: el.href, text: clean(text(el))});
      if (el.shadowRoot) walkLinks(el.shadowRoot);
    }
  }

  function walkBlocks(el) {
    const tag = el.tagName.toUpperCase();
    if (SKIP.has(tag) || el.getAttribute('aria-hidden') === 'true') return;
    const kind = BLOCKS[tag];
    const nested = kind && el.querySelector('p,ul,ol,li,pre,h1,h2,h3,h4,h5,h6');
    if (kind && !(nested && (tag === 'LI' || tag === 'BLOCKQUOTE'))) {
      const t = kind === 'code' ? text(el).replace(/^\s*\n|\s+$/g, '') : clean(text(el));
      if (t) blocks.push({kind, text: t});
      return;
    }
    for (const child of kids(el)) walkBlocks(child);
  }

  function findAll(root, selector, out) {
    out.push(...root.querySelectorAll(selector));
    for (const el of root.querySelectorAll('*'))
      if (el.shadowRoot) findAll(el.shadowRoot, selector, out);
    return out;
  }

  function collectQuiz() {
    const inputs = findAll(document,
      'input[type=radio],input[type=checkbox],[role=radio],[role=checkbox]', []);
    const groups = new Map();
    for (const input of inputs) {
      const group = input.closest('fieldset,[role=radiogroup],[role=group]')
        || input.getRootNode().host || document.body;
      if (!groups.has(group)) groups.set(group, []);
      groups.get(group).push(input);
    }
    for (const [group, items] of groups) {
      const legend = group.querySelector && group.querySelector('legend');
      const question = clean(
        (legend && text(legend)) || group.getAttribute?.('aria-label') || '');
      const options = items.map((i) => {
        const label = i.closest('label') || i.parentElement;
        return clean(i.getAttribute('aria-label') || (label && text(label)));
      }).filter(Boolean);
      if (question && options.length >= 2) quiz.push({question, options});
    }
  }


  // ---- trail / trailmix listings: typed items in document order -------------
  const LABELS = new Set(['Task','Module','Project','Superbadge','Badge','Link','Trail',
    'Trailmix','Community','Video','Event','Article','Course','Quiz','Challenge']);
  const DURATION = /~\s*(?:\d+\s*(?:hrs?|hours?|mins?|minutes?)\s*)+/i;
  const POINTS = /\+\s*[\d,]+\s*points?/i;
  const inTrail = (el) => {
    for (let n = el; n; n = n.parentElement || (n.getRootNode && n.getRootNode().host)) {
      if (n.classList && n.classList.contains('tds-dotted-trail')) return true;
    }
    return false;
  };
  function collectItems() {
    const events = [];
    (function dfs(root) {
      for (const el of root.children) {
        const own = el.children.length === 0 ? clean(el.textContent) : '';
        if (el.matches('h2.milestone-title')) {
          events.push({group: true, el});
        } else if (LABELS.has(own) && el.tagName === 'DIV' &&
                   (el.classList.contains('milestone-step-type') || inTrail(el))) {
          el.setAttribute('data-th-label', own);
          events.push({label: own, el});
        }
        if (el.shadowRoot) dfs(el.shadowRoot);
        dfs(el);
      }
    })(document);
    const out = [];
    for (const ev of events) {
      if (ev.group) {
        out.push({label: 'Task', title: clean(text(ev.el)), href: '', description: '',
                  duration: '', points: ''});
        continue;
      }
      let cur = ev.el;
      while (cur.parentElement) {
        const p = cur.parentElement;
        if (p.querySelectorAll('[data-th-label]').length !== 1 ||
            p.querySelector('h2.milestone-title')) break;
        cur = p;
      }
      const all = clean(text(cur));
      const h2 = cur.querySelector('h2');
      const a = (h2 && h2.querySelector('a')) || cur.querySelector('a[href]');
      const para = [...cur.querySelectorAll('p')].map((p) => clean(text(p))).find(Boolean);
      const title = clean((h2 && text(h2)) || (a && text(a)) ||
        (a && (a.getAttribute('aria-label') || a.getAttribute('title'))) || '');
      const dur = all.match(DURATION), pts = all.match(POINTS);
      out.push({label: ev.label, title, href: a && a.href ? a.href : '',
                description: para || '', duration: dur ? clean(dur[0]) : '',
                points: pts ? clean(pts[0]) : ''});
    }
    return out;
  }

  walkLinks(document);
  walkBlocks(document.body);
  collectQuiz();
  const h1 = document.querySelector('h1');
  return {
    title: clean(h1 ? text(h1) : document.title),
    docTitle: clean(document.title),
    blocks, links, quiz, items: collectItems(),
    bodyText: clean(text(document.body)).slice(0, 4000),
  };
}
"""

_PRIVATE = re.compile(
    r"(profile (?:is|has been set to) private|(?:profile|badges?) (?:is|are) not public"
    r"|this profile is private)",
    re.IGNORECASE,
)
_TITLE_SUFFIX = re.compile(r"\s*[|\u2013\u2014-]\s*(?:Salesforce )?Trailhead\s*$", re.I)
_BLOCK_KINDS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "code", "quote"})
_WS = re.compile(r"\s+")


def clean_title(title: str, fallback: str = "") -> str:
    """Strip site suffixes / whitespace from a page title."""
    cleaned = _TITLE_SUFFIX.sub("", _WS.sub(" ", title)).strip()
    return cleaned or fallback


def parse_extraction(url: str, raw: Mapping[str, Any], *, base: str | None = None) -> PageContent:
    """Convert the dict produced by :data:`EXTRACT_JS` into a ``PageContent``.

    ``base`` (the post-redirect URL) resolves relative links; defaults to ``url``.
    """
    blocks: list[Block] = []
    for item in raw.get("blocks") or ():
        kind, text = str(item.get("kind", "")), str(item.get("text", ""))
        is_code = kind == "code"
        text = text.strip("\n") if is_code else _WS.sub(" ", text).strip()
        if kind in _BLOCK_KINDS and text and not (blocks and blocks[-1] == Block(kind, text)):
            blocks.append(Block(kind, text))

    links: list[Link] = []
    for item in raw.get("links") or ():
        href = normalize_url(str(item.get("href", "")), base=base or url)
        if href:
            links.append(Link(href, _WS.sub(" ", str(item.get("text", ""))).strip()))

    quiz: list[QuizItem] = []
    for item in raw.get("quiz") or ():
        options = _strip_letters(
            tuple(dict.fromkeys(_WS.sub(" ", str(o)).strip() for o in item.get("options", ())))
        )
        question = _WS.sub(" ", str(item.get("question", ""))).strip()
        entry = QuizItem(question, tuple(o for o in options if o))
        if question and len(entry.options) >= 2 and entry not in quiz:
            quiz.append(entry)

    items: list[Item] = []
    for entry in raw.get("items") or ():
        label = _WS.sub(" ", str(entry.get("label", ""))).strip()
        title = _WS.sub(" ", str(entry.get("title", ""))).strip()
        href = item_url(str(entry.get("href", "")), base or url) if entry.get("href") else ""
        item = Item(
            label=label,
            title=title,
            href=href,
            description=_WS.sub(" ", str(entry.get("description", ""))).strip(),
            duration=_WS.sub(" ", str(entry.get("duration", ""))).strip(),
            points=_WS.sub(" ", str(entry.get("points", ""))).strip(),
        )
        if label and (title or href) and not (items and items[-1] == item):
            items.append(item)

    title = clean_title(str(raw.get("title") or ""), clean_title(str(raw.get("docTitle") or "")))
    private = bool(_PRIVATE.search(str(raw.get("bodyText") or "")))
    return PageContent(
        url=url,
        title=title,
        blocks=tuple(blocks),
        links=tuple(links),
        quiz=tuple(quiz),
        private=private,
        items=tuple(items),
    )


def _strip_letters(options: tuple[str, ...]) -> tuple[str, ...]:
    """Drop screen-reader prefixes ("A ", "B ", ...) Trailhead puts on every option."""
    if len(options) >= 2 and all(o.startswith(f"{chr(65 + i)} ") for i, o in enumerate(options)):
        return tuple(o[2:].lstrip() for o in options)
    return options


def blocks_to_markdown(blocks: Sequence[Block]) -> str:
    """Render scraped blocks as (prompt-friendly) Markdown."""
    out: list[str] = []
    for block in blocks:
        match block.kind:
            case "code":
                fence = "`" * max(3, _longest_backtick_run(block.text) + 1)
                out.append(f"{fence}\n{block.text}\n{fence}")
            case "li":
                out.append(f"- {block.text}")
            case "quote":
                out.append(f"> {block.text}")
            case "p":
                out.append(block.text)
            case kind:
                out.append(f"{'#' * int(kind[1])} {block.text}")
    return "\n\n".join(out)


def _longest_backtick_run(text: str) -> int:
    return max((len(m) for m in re.findall(r"`+", text)), default=0)
