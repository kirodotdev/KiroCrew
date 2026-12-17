//! A bot's text as Slack Block Kit `markdown` blocks (the Python server's
//! `markdown.py`).
//!
//! A `markdown` block renders standard Markdown, tables included, where a plain
//! `text` field is Slack's own mrkdwn. Slack caps all `markdown` blocks of one
//! payload at 12,000 characters together, so a longer text is cut into several
//! posts between paragraphs, code fences and tables (see [`split`]), each carrying
//! the same part as its `text` fallback.

use serde_json::{Map, Value, json};

/// Slack's cap on the summed `text` of every `markdown` block in one payload.
pub const MARKDOWN_MAX: usize = 12_000;
pub const FORMAT_MARKDOWN: &str = "markdown";
pub const FORMAT_MRKDWN: &str = "mrkdwn";
/// Errors Slack gives a block it will not take; the post is then sent as text.
pub const BLOCK_REFUSALS: [&str; 2] = ["invalid_blocks", "invalid_blocks_format"];

fn clen(s: &str) -> usize {
    s.chars().count()
}

/// The byte index of the `n`-th character of `s`, or its length.
fn at(s: &str, n: usize) -> usize {
    s.char_indices().nth(n).map_or(s.len(), |(i, _)| i)
}

pub fn check_format(fmt: &str) -> Result<&str, String> {
    if fmt == FORMAT_MARKDOWN || fmt == FORMAT_MRKDWN {
        Ok(fmt)
    } else {
        Err(format!(
            "format must be one of {FORMAT_MARKDOWN}, {FORMAT_MRKDWN}"
        ))
    }
}

/// Byte ranges of fenced blocks (```...```) and inline code spans (`...`).
fn code_spans(text: &str) -> Vec<(usize, usize)> {
    let b = text.as_bytes();
    let mut out = Vec::new();
    let mut i = 0;
    while i < b.len() {
        if b[i] == b'`' {
            if text[i..].starts_with("```")
                && let Some(e) = text[i + 3..].find("```")
            {
                out.push((i, i + 6 + e));
                i += 6 + e;
                continue;
            }
            let rest = &text[i + 1..];
            if let Some(k) = rest.find(['`', '\n'])
                && rest.as_bytes()[k] == b'`'
            {
                out.push((i, i + k + 2));
                i += k + 2;
                continue;
            }
        }
        i += 1;
    }
    out
}

/// `<url|label>` at the start of `s`, as `(bytes used, url, label)`.
fn slack_link(s: &str) -> Option<(usize, &str, &str)> {
    let rest = s.strip_prefix('<')?;
    let scheme = ["https:", "http:", "mailto:"]
        .into_iter()
        .find(|p| rest.starts_with(p))?;
    let url_end = rest
        .find(|c: char| c == '|' || c == '<' || c == '>' || c.is_whitespace())
        .unwrap_or(rest.len());
    if url_end <= scheme.len() || !rest[url_end..].starts_with('|') {
        return None;
    }
    let after = &rest[url_end + 1..];
    let label_end = after.find(['<', '>'])?;
    if label_end == 0 || !after[label_end..].starts_with('>') {
        return None;
    }
    Some((
        1 + url_end + 1 + label_end + 1,
        &rest[..url_end],
        &after[..label_end],
    ))
}

fn links(span: &str, out: &mut String) {
    let mut i = 0;
    while i < span.len() {
        if span.as_bytes()[i] == b'<'
            && let Some((used, url, label)) = slack_link(&span[i..])
        {
            out.push('[');
            for c in label.chars() {
                if c == '[' || c == ']' {
                    out.push('\\');
                }
                out.push(c);
            }
            out.push_str("](");
            out.push_str(url);
            out.push(')');
            i += used;
            continue;
        }
        let c = span[i..].chars().next().unwrap_or(' ');
        out.push(c);
        i += c.len_utf8();
    }
}

/// `text` with mrkdwn `<url|label>` links rewritten as `[label](url)`, outside code.
pub fn to_markdown(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut last = 0;
    for (start, end) in code_spans(text) {
        links(&text[last..start], &mut out);
        out.push_str(&text[start..end]);
        last = end;
    }
    links(&text[last..], &mut out);
    out
}

/// A fence's opening run (three or more backticks or tildes) on `line`, if any.
fn fence_marker(line: &str) -> Option<&str> {
    let t = line.trim_start();
    for c in ['`', '~'] {
        let n = t.len() - t.trim_start_matches(c).len();
        if n >= 3 {
            return Some(&t[..n]);
        }
    }
    None
}

fn is_row(line: &str) -> bool {
    line.trim_start().starts_with('|')
}

fn blank(line: &str) -> bool {
    line.trim().is_empty()
}

#[derive(PartialEq, Clone, Copy)]
enum Kind {
    Fence,
    Table,
    Text,
}

/// `text` as `(kind, chunk)` units a cut may fall between; the blank lines after a
/// unit belong to it, so the units join back to `text`.
fn units(text: &str) -> Vec<(Kind, String)> {
    let lines: Vec<&str> = text.split_inclusive('\n').collect();
    let mut out = Vec::new();
    let mut i = 0;
    while i < lines.len() {
        let mut j = i + 1;
        let kind = if let Some(marker) = fence_marker(lines[i]) {
            while j < lines.len() && !lines[j].trim_start().starts_with(marker) {
                j += 1;
            }
            j = (j + 1).min(lines.len());
            Kind::Fence
        } else if is_row(lines[i]) {
            while j < lines.len() && is_row(lines[j]) {
                j += 1;
            }
            Kind::Table
        } else {
            while j < lines.len()
                && !blank(lines[j])
                && !blank(lines[i])
                && fence_marker(lines[j]).is_none()
                && !is_row(lines[j])
            {
                j += 1;
            }
            Kind::Text
        };
        while j < lines.len() && blank(lines[j]) {
            j += 1;
        }
        out.push((kind, lines[i..j].concat()));
        i = j;
    }
    out
}

/// `text` cut into parts of at most `limit` characters, at a line break when one fits.
fn cut(mut text: &str, limit: usize) -> Vec<String> {
    let mut parts = Vec::new();
    while clen(text) > limit {
        let b = at(text, limit);
        let c = match text[..b].rfind('\n') {
            Some(i) if i > 0 => i + 1,
            _ => b,
        };
        parts.push(text[..c].to_string());
        text = &text[c..];
    }
    if !text.is_empty() {
        parts.push(text.to_string());
    }
    parts
}

/// A fenced block too long for one part, as several blocks each closed and reopened.
fn refence(fence: &str, limit: usize) -> Vec<String> {
    let (opener, body) = fence.split_once('\n').unwrap_or((fence, ""));
    let marker = fence_marker(opener).unwrap_or("```");
    let opener = format!("{opener}\n");
    let closer = format!("{marker}\n");
    let mut lines: Vec<&str> = body.split_inclusive('\n').collect();
    while lines.last().is_some_and(|l| blank(l)) {
        lines.pop();
    }
    if lines
        .last()
        .is_some_and(|l| l.trim_start().starts_with(marker))
    {
        lines.pop();
    }
    let budget = limit
        .saturating_sub(clen(&opener) + clen(&closer) + 1)
        .max(1);
    let pieces: Vec<String> = cut(&lines.concat(), budget)
        .into_iter()
        .map(|p| format!("{opener}{}\n{closer}", p.trim_end_matches('\n')))
        .collect();
    if pieces.is_empty() {
        cut(fence, limit)
    } else {
        pieces
    }
}

/// `text` as `(part, as_block)` posts of at most `limit` characters each.
///
/// A cut falls between paragraphs, code fences and tables, never inside one. A
/// single unit past `limit` is cut on its own: a fence into several fences, a
/// paragraph at line breaks, and a table at row breaks into posts sent as text
/// (`as_block` false), since a table cut in two has no header in its second half.
pub fn split(text: &str, limit: usize) -> Vec<(String, bool)> {
    let mut parts = Vec::new();
    let mut current = String::new();
    for (kind, unit) in units(text) {
        if clen(&current) + clen(&unit) <= limit {
            current.push_str(&unit);
            continue;
        }
        if !current.is_empty() {
            parts.push((std::mem::take(&mut current), true));
        }
        if clen(&unit) <= limit {
            current = unit;
            continue;
        }
        // From here the unit is a post or posts of its own: no blank lines after it.
        let unit = format!("{}\n", unit.trim_end_matches('\n'));
        if clen(&unit) <= limit {
            parts.push((unit, true));
        } else if kind == Kind::Fence {
            parts.extend(refence(&unit, limit).into_iter().map(|p| (p, true)));
        } else {
            let block = kind != Kind::Table;
            parts.extend(cut(&unit, limit).into_iter().map(|p| (p, block)));
        }
    }
    if !current.is_empty() || parts.is_empty() {
        parts.push((current, true));
    }
    parts
}

fn block_body(text: String) -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("blocks".into(), json!([{"type": "markdown", "text": text}]));
    m.insert("text".into(), Value::String(text));
    m
}

fn text_body(text: String) -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("text".into(), Value::String(text));
    m
}

/// The `chat.postMessage` bodies, in order, that post `text` in `fmt`.
pub fn bodies(text: &str, fmt: &str) -> Result<Vec<Map<String, Value>>, String> {
    if check_format(fmt)? == FORMAT_MRKDWN {
        return Ok(vec![text_body(text.into())]);
    }
    Ok(split(&to_markdown(text), MARKDOWN_MAX)
        .into_iter()
        .map(|(p, block)| if block { block_body(p) } else { text_body(p) })
        .collect())
}

/// The `chat.update` body that rewrites a message as `text` in `fmt`.
///
/// An edit is one message, so a text over the block cap is sent as mrkdwn text.
/// A `text` sent with no `blocks` makes Slack drop the message's old blocks.
pub fn update_body(text: &str, fmt: &str) -> Result<Map<String, Value>, String> {
    let md = to_markdown(text);
    if check_format(fmt)? == FORMAT_MRKDWN || clen(&md) > MARKDOWN_MAX {
        return Ok(text_body(text.into()));
    }
    Ok(block_body(md))
}

#[cfg(test)]
mod tests {
    use super::*;

    const TABLE: &str = "## Moves\n\n| Team | Day |\n| ---- | --- |\n| Design | Monday |";

    fn joined(parts: &[(String, bool)]) -> String {
        parts.iter().map(|(p, _)| p.as_str()).collect()
    }

    #[test]
    fn a_table_is_one_markdown_block_with_the_text_as_fallback() {
        let b = bodies(TABLE, "markdown").unwrap();
        assert_eq!(b.len(), 1);
        assert_eq!(b[0]["blocks"], json!([{"type": "markdown", "text": TABLE}]));
        assert_eq!(b[0]["text"], TABLE);
    }

    #[test]
    fn mrkdwn_is_text_only_and_an_unknown_format_is_refused() {
        let b = bodies("*x*", "mrkdwn").unwrap();
        assert!(!b[0].contains_key("blocks") && b[0]["text"] == "*x*");
        assert_eq!(
            bodies("x", "html").unwrap_err(),
            "format must be one of markdown, mrkdwn"
        );
    }

    #[test]
    fn mentions_stay_and_mrkdwn_links_become_markdown_outside_code() {
        let text = "<@W1> see <#C123> and <https://x.example/a|the [plan]>, `<https://k|v>`";
        assert_eq!(
            to_markdown(text),
            "<@W1> see <#C123> and [the \\[plan\\]](https://x.example/a), `<https://k|v>`"
        );
        assert_eq!(
            to_markdown("<https:|x> <ftp://a|b>"),
            "<https:|x> <ftp://a|b>"
        );
    }

    #[test]
    fn a_long_text_is_cut_at_line_breaks_and_joins_back() {
        let text = format!("{}\n", "x".repeat(99)).repeat(250);
        let parts = split(&text, MARKDOWN_MAX);
        assert_eq!(parts.len(), 3);
        assert!(parts.iter().all(|(p, b)| *b && clen(p) <= MARKDOWN_MAX));
        assert_eq!(joined(&parts), text);
    }

    #[test]
    fn a_cut_falls_between_paragraphs() {
        let text: String = (0..6)
            .map(|n| format!("p{n} {}\n\n", "w".repeat(40)))
            .collect();
        let parts = split(&text, 100);
        assert_eq!(joined(&parts), text);
        assert!(
            parts
                .iter()
                .all(|(p, _)| p.starts_with('p') && p.ends_with("\n\n"))
        );
    }

    #[test]
    fn a_code_fence_is_never_cut() {
        let fence = format!("```python\n{}```\n", "x = 1\n".repeat(10));
        let text = format!("intro {}\n\n{fence}after\n", "w".repeat(60));
        let parts = split(&text, 100);
        assert_eq!(joined(&parts), text);
        assert!(parts.iter().any(|(p, _)| p.starts_with(&fence)));
        assert!(parts.iter().all(|(p, _)| p.matches("```").count() % 2 == 0));
    }

    #[test]
    fn a_table_is_never_cut() {
        let table = format!("| a | b |\n| - | - |\n{}", "| 1 | 2 |\n".repeat(8));
        let intro = format!("intro {}\n\n", "w".repeat(60));
        let text = format!("{intro}{table}\nafter\n");
        assert_eq!(
            split(&text, 100),
            vec![(intro, true), (table, true), ("after\n".into(), true)]
        );
    }

    #[test]
    fn a_fence_past_the_cap_is_closed_and_reopened_in_each_part() {
        let fence = format!("```sh\n{}```\n", "echo hello world\n".repeat(20));
        let parts = split(&fence, 100);
        assert!(parts.len() > 1);
        let mut body = String::new();
        for (p, block) in &parts {
            assert!(*block && clen(p) <= 100);
            assert!(p.starts_with("```sh\n") && p.ends_with("\n```\n"));
            body.push_str(&p[6..p.len() - 4]);
        }
        assert_eq!(body, "echo hello world\n".repeat(20));
    }

    #[test]
    fn a_table_past_the_cap_is_text_cut_at_rows() {
        let table = format!(
            "| a | b |\n| - | - |\n{}",
            format!("| {} | 2 |\n", "v".repeat(100)).repeat(150)
        );
        let b = bodies(&format!("before\n\n{table}\nafter"), "markdown").unwrap();
        assert_eq!(b[0]["text"], "before\n\n");
        let rows: Vec<_> = b
            .iter()
            .filter(|m| m["text"].as_str().unwrap().starts_with('|'))
            .collect();
        assert_eq!(rows.len(), 2);
        assert!(rows.iter().all(|m| !m.contains_key("blocks")));
        let back: String = rows.iter().map(|m| m["text"].as_str().unwrap()).collect();
        assert_eq!(back, table);
        assert!(b.last().unwrap().contains_key("blocks"));
    }

    #[test]
    fn an_edit_keeps_the_block_unless_mrkdwn_or_past_the_cap() {
        assert_eq!(
            update_body(TABLE, "markdown").unwrap()["blocks"][0]["text"],
            TABLE
        );
        assert!(!update_body("*x*", "mrkdwn").unwrap().contains_key("blocks"));
        let long = "y".repeat(MARKDOWN_MAX + 1);
        assert!(
            !update_body(&long, "markdown")
                .unwrap()
                .contains_key("blocks")
        );
    }

    #[test]
    fn lengths_count_characters_not_bytes() {
        let text = "é".repeat(MARKDOWN_MAX);
        assert_eq!(split(&text, MARKDOWN_MAX).len(), 1);
    }
}
