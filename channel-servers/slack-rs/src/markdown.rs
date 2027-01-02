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

/// Whether `rest`, the text after a `<!`, makes it a whole channel-wide or user-group
/// ping: `channel>`, `here>`, `everyone>` or `subteam^ID>`, each with or without a
/// `|label`.
fn is_ping(rest: &str) -> bool {
    let Some((inner, _)) = rest.split_once('>') else {
        return false;
    };
    let token = inner.split('|').next().unwrap_or("").to_ascii_lowercase();
    match token.strip_prefix("subteam^") {
        _ if inner.contains('<') => false,
        Some(id) => !id.is_empty() && id.bytes().all(|b| b.is_ascii_alphanumeric()),
        None => ["channel", "here", "everyone"].contains(&token.as_str()),
    }
}

/// `text` with every such ping broken by a zero-width space, as the built-in reply path
/// does: Slack shows `<\u{200b}!here>` as written and notifies no one. Runs before a text
/// is cut into parts, so the added character counts toward the block cap.
pub fn defang_broadcast(text: &str) -> String {
    let mut parts = text.split("<!");
    let mut out = parts.next().unwrap_or("").to_string();
    for rest in parts {
        out.push_str(if is_ping(rest) { "<\u{200b}!" } else { "<!" });
        out.push_str(rest);
    }
    out
}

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

/// The length in bytes of the run of ASCII `c` starting at byte `i`.
fn run(b: &[u8], i: usize, c: u8) -> usize {
    b[i..].iter().take_while(|&&x| x == c).count()
}

/// Whether `line` closes a fence opened by `marker`: a run of at least as many of
/// the same character, then only spaces or tabs.
fn closes(line: &str, marker: &str) -> bool {
    let t = line.trim_start_matches(' ');
    if line.len() - t.len() > 3 {
        return false; // four spaces of indent make it code, not a fence line
    }
    let w = run(t.as_bytes(), 0, marker.as_bytes()[0]);
    w >= marker.len() && t[w..].trim_matches([' ', '\t', '\r', '\n']).is_empty()
}

/// Byte ranges of every fenced block and inline code span in `text`.
///
/// A fence opens on a line that starts (after spaces or tabs) with three or more
/// backticks or tildes and closes on the first later line that starts with at
/// least as many of the same character, or at the end; `units` reads fences the
/// same way. An inline span opens on a run of backticks and closes on the next run
/// of exactly that length; a run with no such closer is literal.
fn code_spans(text: &str) -> Vec<(usize, usize)> {
    let b = text.as_bytes();
    let n = b.len();
    let mut out = Vec::new();
    let mut i = 0;
    while i < n {
        if i == 0 || b[i - 1] == b'\n' {
            let mut j = i;
            while j < n && b[j] == b' ' && j - i < 3 {
                j += 1;
            }
            if j < n && (b[j] == b'`' || b[j] == b'~') && run(b, j, b[j]) >= 3 {
                let marker = &text[j..j + run(b, j, b[j])];
                let mut end = text[j..].find('\n').map(|k| j + k);
                while let Some(nl) = end {
                    let line_end = text[nl + 1..].find('\n').map(|k| nl + 1 + k);
                    let line = &text[nl + 1..line_end.map_or(n, |e| e + 1)];
                    if closes(line, marker) {
                        end = Some(line_end.map_or(n, |e| e + 1));
                        break;
                    }
                    end = line_end;
                }
                let stop = end.unwrap_or(n);
                out.push((i, stop));
                i = stop;
                continue;
            }
        }
        if b[i] == b'`' {
            let width = run(b, i, b'`');
            let mut k = text[i + width..].find('`').map(|x| i + width + x);
            while let Some(at) = k {
                let w = run(b, at, b'`');
                if w == width {
                    break;
                }
                k = text[at + w..].find('`').map(|x| at + w + x);
            }
            if let Some(at) = k {
                out.push((i, at + width));
                i = at + width;
            } else {
                i += width;
            }
            continue;
        }
        i += 1;
    }
    out
}

/// `text` with `prose` applied to every span outside code.
fn outside_code(text: &str, prose: fn(&str, &mut String)) -> String {
    let mut out = String::with_capacity(text.len());
    let mut last = 0;
    for (start, end) in code_spans(text) {
        prose(&text[last..start], &mut out);
        out.push_str(&text[start..end]);
        last = end;
    }
    prose(&text[last..], &mut out);
    out
}

/// A Markdown `[label](url)` link at the start of `s`, as `(bytes used, url, label)`;
/// the label keeps its escapes.
fn md_link(s: &str) -> Option<(usize, &str, &str)> {
    let rest = s.strip_prefix('[')?;
    let mut chars = rest.char_indices();
    let label_end = loop {
        match chars.next()? {
            (_, '\\') => match chars.next()? {
                (_, '\n') => return None,
                _ => continue,
            },
            (i, ']') => break i,
            (_, '\n') => return None,
            _ => {}
        }
    };
    if label_end == 0 {
        return None;
    }
    let after = rest[label_end + 1..].strip_prefix('(')?;
    if let Some(inner) = after.strip_prefix('<') {
        let scheme = ["https:", "http:", "mailto:"]
            .into_iter()
            .find(|p| inner.starts_with(p))?;
        let url_end = inner
            .find(|c: char| c == '<' || c == '>' || c.is_whitespace())
            .unwrap_or(inner.len());
        if url_end <= scheme.len() || !inner[url_end..].starts_with(">)") {
            return None;
        }
        return Some((
            1 + label_end + 3 + url_end + 2,
            &inner[..url_end],
            &rest[..label_end],
        ));
    }
    let scheme = ["https:", "http:", "mailto:"]
        .into_iter()
        .find(|p| after.starts_with(p))?;
    // A bare destination may hold one level of balanced parentheses, as in
    // `Draft_(2026).pdf`; it ends at the `)` that closes the link.
    let mut url_end = scheme.len();
    loop {
        let c = after[url_end..].chars().next()?;
        match c {
            ')' => break,
            '(' => {
                let inner = &after[url_end + 1..];
                let close = inner.find(|c: char| c == '(' || c == ')' || c.is_whitespace())?;
                if !inner[close..].starts_with(')') {
                    return None;
                }
                url_end += close + 2;
            }
            c if c.is_whitespace() => return None,
            c => url_end += c.len_utf8(),
        }
    }
    if url_end <= scheme.len() {
        return None;
    }
    Some((
        1 + label_end + 2 + url_end + 1,
        &after[..url_end],
        &rest[..label_end],
    ))
}

/// `text` as it must appear inside a Slack `<url|label>`: `&`, `<`, `>` escaped.
fn slack_escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

/// Prose with each Markdown `[label](url)` as Slack's `<url|label>`: the label's
/// `&`, `<` and `>` escaped, a `|` in the URL written `%7C`, everything else as
/// written.
fn mrkdwn_prose(span: &str, out: &mut String) {
    let mut i = 0;
    while i < span.len() {
        let rest = &span[i..];
        if rest.starts_with('[')
            && let Some((used, url, label)) = md_link(rest)
        {
            let label = label.replace("\\[", "[").replace("\\]", "]");
            out.push_str(&format!(
                "<{}|{}>",
                url.replace('|', "%7C"),
                slack_escape(&label)
            ));
            i += used;
            continue;
        }
        let c = rest.chars().next().unwrap_or(' ');
        out.push(c);
        i += c.len_utf8();
    }
}

/// The `text` fallback for Markdown `md`: each `[label](url)` outside code as Slack's
/// `<url|label>`, every other character as written. Nothing else is rewritten: each
/// wider rewrite (emphasis, headings) changed literal text somewhere a review could
/// find.
pub fn to_mrkdwn(md: &str) -> String {
    outside_code(md, mrkdwn_prose)
}

/// A fence's opening run (three or more backticks or tildes) on `line`, if any.
fn fence_marker(line: &str) -> Option<&str> {
    let t = line.trim_start_matches(' ');
    if line.len() - t.len() > 3 {
        return None;
    }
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
            while j < lines.len() && !closes(lines[j], marker) {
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
            Some(i) => i + 1,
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
/// The index of the last line of `lines` that is not blank.
fn last_line(lines: &[&str]) -> Option<usize> {
    lines.iter().rposition(|l| !blank(l))
}

/// Whether fence unit `fence` ends with its closing line (blank lines after it aside).
fn closed(fence: &str) -> bool {
    let lines: Vec<&str> = fence.split_inclusive('\n').collect();
    let marker = fence_marker(lines[0]).unwrap_or("```");
    last_line(&lines).is_some_and(|last| last > 0 && closes(lines[last], marker))
}

fn refence(fence: &str, limit: usize) -> Vec<String> {
    let (opener, body) = fence.split_once('\n').unwrap_or((fence, ""));
    let marker = fence_marker(opener).unwrap_or("```");
    let opener = format!("{opener}\n");
    let closer = format!("{marker}\n");
    let mut lines: Vec<&str> = body.split_inclusive('\n').collect();
    if let Some(last) = last_line(&lines)
        && closes(lines[last], marker)
    {
        lines.truncate(last); // the closing line and the blank lines after it
    }
    let budget = limit.saturating_sub(clen(&opener) + clen(&closer) + 1);
    if budget < limit / 2 {
        // An opener that eats half the cap would be repeated into a flood of posts.
        return Vec::new();
    }
    if lines.iter().any(|l| clen(l) > budget) {
        // A code line longer than a part would be cut, and re-fencing the cut adds a
        // newline the code does not have; the fence goes out as plain cut text.
        return Vec::new();
    }
    let pieces: Vec<String> = cut(&lines.concat(), budget)
        .into_iter()
        .map(|p| {
            let nl = if p.ends_with('\n') { "" } else { "\n" };
            format!("{opener}{p}{nl}{closer}")
        })
        .collect();
    // A fence with no body (its opening line alone past the cap) is cut as plain text.
    pieces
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
        if !current.trim().is_empty() {
            parts.push((std::mem::take(&mut current), true));
        }
        current.clear();
        if clen(&unit) <= limit {
            current = unit;
            continue;
        }
        // From here the unit is a post or posts of its own: no blank lines after it.
        // except in a fence left open, where they are code.
        let unit = if kind != Kind::Fence || closed(&unit) {
            let nl = if unit.ends_with('\n') { "\n" } else { "" };
            format!("{}{nl}", unit.trim_end_matches('\n'))
        } else {
            unit
        };
        if clen(&unit) <= limit {
            parts.push((unit, true));
        } else if kind == Kind::Fence {
            let fenced = refence(&unit, limit);
            // Empty means a code line too long for a part: plain text, cut, nothing added.
            let plain = if fenced.is_empty() {
                cut(&unit, limit)
            } else {
                Vec::new()
            };
            parts.extend(fenced.into_iter().map(|p| (p, true)));
            parts.extend(plain.into_iter().map(|p| (p, false)));
        } else {
            let block = kind != Kind::Table;
            // A tail of only line breaks would post an empty message; in a fence
            // (above) such a tail is code and stays.
            parts.extend(
                cut(&unit, limit)
                    .into_iter()
                    .filter(|p| !p.trim().is_empty())
                    .map(|p| (p, block)),
            );
        }
    }
    if !current.trim().is_empty() || parts.is_empty() {
        parts.push((current, true));
    }
    parts
}

fn block_body(text: String) -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("text".into(), Value::String(to_mrkdwn(&text)));
    m.insert("blocks".into(), json!([{"type": "markdown", "text": text}]));
    m
}

fn text_body(text: String) -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("text".into(), Value::String(text));
    m
}

/// The `chat.postMessage` bodies, in order, that post `text` in `fmt`, pings defanged.
pub fn bodies(text: &str, fmt: &str) -> Result<Vec<Map<String, Value>>, String> {
    let text = &defang_broadcast(text);
    if check_format(fmt)? == FORMAT_MRKDWN {
        return Ok(vec![text_body(text.into())]);
    }
    Ok(split(text, MARKDOWN_MAX)
        .into_iter()
        .map(|(p, block)| {
            if block {
                block_body(p)
            } else {
                // A text-only part is a cut table or fence: sent exactly as cut, with
                // Slack's mrkdwn off, since a fragment without its opening fence would
                // otherwise render its code's * and _ as formatting.
                let mut m = text_body(p);
                m.insert("mrkdwn".into(), Value::Bool(false));
                m
            }
        })
        .collect())
}

/// The `chat.update` body that rewrites a message as `text` in `fmt`, pings defanged.
///
/// An edit is one message, so a text over the block cap is sent as mrkdwn text.
/// A text-only edit sends `blocks: []`, so the message's old blocks go.
pub fn update_body(text: &str, fmt: &str) -> Result<Map<String, Value>, String> {
    let text = &defang_broadcast(text);
    let cleared = |text: String| {
        let mut m = text_body(text);
        m.insert("blocks".into(), json!([]));
        m
    };
    if check_format(fmt)? == FORMAT_MRKDWN {
        return Ok(cleared(text.into()));
    }
    if clen(text) > MARKDOWN_MAX {
        return Ok(cleared(to_mrkdwn(text)));
    }
    Ok(block_body(text.into()))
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
    fn slack_tokens_reach_the_block_unchanged() {
        // Real Slack renders each of these in a markdown block as it does in mrkdwn
        // (a user, a channel and a link element; checked live), so none is rewritten.
        let text = "<@W1> see <#C123> and <https://x.example/a|the [plan]>, `<https://k|v>`";
        let b = bodies(text, "markdown").unwrap();
        assert_eq!(b[0]["blocks"][0]["text"], text);
        assert_eq!(b[0]["text"], text);
    }

    #[test]
    fn a_channel_or_group_ping_is_broken_in_a_post_and_in_an_edit() {
        let pings = "<!channel> <!here|here> <!Everyone> <!subteam^S012AB> `<!here>`";
        let kept = " <@U1> (?<!channel) <!DOCTYPE html> <!here <!subteam^> <!hereby>";
        let text = format!("{pings}{kept}");
        let want = json!(pings.replace("<!", "<\u{200b}!") + kept);
        for fmt in [FORMAT_MARKDOWN, FORMAT_MRKDWN] {
            let mut sent = bodies(&text, fmt).unwrap();
            sent.push(update_body(&text, fmt).unwrap());
            for body in sent {
                assert_eq!(body["text"], want);
                if fmt == FORMAT_MARKDOWN {
                    assert_eq!(body["blocks"][0]["text"], want);
                }
            }
        }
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
        assert_eq!(update_body("*x*", "mrkdwn").unwrap()["blocks"], json!([]));
        let tail = "y".repeat(MARKDOWN_MAX);
        let long = update_body(
            &format!("**Done** [docs](https://d.example)\n{tail}"),
            "markdown",
        );
        assert_eq!(
            Value::Object(long.unwrap()),
            json!({"text": format!("**Done** <https://d.example|docs>\n{tail}"), "blocks": []})
        );
        assert_eq!(update_body("**x**", "mrkdwn").unwrap()["text"], "**x**");
    }

    #[test]
    fn lengths_count_characters_not_bytes() {
        let text = "é".repeat(MARKDOWN_MAX);
        assert_eq!(split(&text, MARKDOWN_MAX).len(), 1);
    }

    #[test]
    fn a_fence_cut_in_parts_keeps_its_blank_lines() {
        let body = format!(
            "{}{}{}\n",
            "x".repeat(11978),
            "\n".repeat(10),
            "y".repeat(30)
        );
        let parts = split(&format!("```text\n{body}```\n"), MARKDOWN_MAX);
        assert_eq!(parts.len(), 2);
        let back: String = parts.iter().map(|(p, _)| &p[8..p.len() - 4]).collect();
        assert_eq!(back, body);
    }

    #[test]
    fn a_fence_whose_opening_line_alone_passes_the_cap_is_kept() {
        let text = format!("```{}", "x".repeat(150));
        assert_eq!(joined(&split(&text, 100)), text);
    }

    #[test]
    fn a_fence_with_a_huge_opening_line_is_not_repeated_into_many_posts() {
        let text = format!("```{}\n{}\n```\n", "x".repeat(12000), "z".repeat(100));
        let parts = split(&text, MARKDOWN_MAX);
        assert_eq!(parts.len(), 2);
        assert_eq!(joined(&parts), text);
        assert!(parts.iter().all(|(p, _)| clen(p) <= MARKDOWN_MAX));
    }

    #[test]
    fn a_fence_closes_only_on_a_bare_marker_line() {
        let fence = format!("~~~text\n{}~~~literal\n**kept**\n~~~\n", "a\n".repeat(7000));
        let parts = split(&fence, MARKDOWN_MAX);
        assert_eq!(
            parts
                .iter()
                .map(|(p, _)| p.matches("~~~literal").count())
                .sum::<usize>(),
            1
        );
        assert!(to_mrkdwn(&parts.last().unwrap().0).contains("**kept**"));
    }

    #[test]
    fn a_markdown_link_in_angle_brackets_becomes_a_slack_link() {
        let md = "[draft](<https://e.example/draft).pdf>)";
        assert_eq!(to_mrkdwn(md), "<https://e.example/draft).pdf|draft>");
    }

    #[test]
    fn a_long_line_with_no_break_posts_no_empty_message() {
        let parts = split(&"x".repeat(250), 100);
        assert_eq!(
            parts.iter().map(|(p, _)| clen(p)).collect::<Vec<_>>(),
            vec![100, 100, 50]
        );
    }

    #[test]
    fn an_open_fence_keeps_its_trailing_blank_lines() {
        let text = format!("```\n{}\n\n", "a\n".repeat(60));
        let body: String = split(&text, 100)
            .iter()
            .map(|(p, _)| &p[4..p.len() - 4])
            .collect();
        assert_eq!(body, format!("{}\n\n", "a\n".repeat(60)));
    }

    #[test]
    fn a_fence_cut_in_parts_keeps_a_whitespace_only_last_line() {
        let body = format!("{}\n{}\n", "x".repeat(11980), " ".repeat(8));
        let parts = split(&format!("```text\n{body}```\n"), MARKDOWN_MAX);
        let back: String = parts.iter().map(|(p, _)| &p[8..p.len() - 4]).collect();
        assert_eq!(back, body);
    }

    #[test]
    fn an_indented_backtick_line_does_not_close_a_fence() {
        let fence = format!("```text\n{}    ```\n**kept**\n```\n", "a\n".repeat(7000));
        let parts = split(&fence, MARKDOWN_MAX);
        assert_eq!(
            parts
                .iter()
                .map(|(p, _)| p.matches("    ```\n").count())
                .sum::<usize>(),
            1
        );
        assert!(
            parts
                .iter()
                .all(|(p, _)| p.starts_with("```text\n") && p.ends_with("```\n"))
        );
    }

    #[test]
    fn a_leading_blank_line_posts_no_empty_message() {
        let parts = split(&format!("\n{}", "x".repeat(120)), 100);
        assert!(parts.iter().all(|(p, _)| !p.trim().is_empty()));
    }

    #[test]
    fn a_fence_with_a_code_line_too_long_for_a_part_goes_out_as_exact_text() {
        let fence = format!("```json\n{{\"k\": \"{}\"}}\n```\n", "v".repeat(13000));
        let parts = split(&fence, MARKDOWN_MAX);
        assert!(parts.iter().all(|(_, block)| !block));
        assert_eq!(joined(&parts), fence);
    }

    #[test]
    fn a_cut_fence_goes_out_exactly_as_cut_with_no_prose_rewrite() {
        let fence = format!(
            "```json\n{{\"k\": \"{}\"}}\n**kw** ~~x~~ [a](https://a.example)\n```\n",
            "v".repeat(13000)
        );
        let b = bodies(&fence, "markdown").unwrap();
        assert!(b.iter().all(|m| !m.contains_key("blocks")));
        let back: String = b.iter().map(|m| m["text"].as_str().unwrap()).collect();
        assert_eq!(back, fence);
    }

    #[test]
    fn a_markdown_link_with_balanced_parentheses_becomes_a_slack_link() {
        assert_eq!(
            to_mrkdwn("[Draft](https://e.example/Draft_(2026).pdf)"),
            "<https://e.example/Draft_(2026).pdf|Draft>"
        );
    }

    #[test]
    fn a_leading_blank_line_in_a_refenced_fence_adds_no_blank_line() {
        let opener = "```\n";
        let budget = 100 - opener.len() - "```\n".len() - 1;
        let body = format!("\n{}\nz\n", "y".repeat(budget - 1));
        let parts = split(&format!("{opener}{body}```\n"), 100);
        let back: String = parts.iter().map(|(p, _)| &p[4..p.len() - 4]).collect();
        assert_eq!(back, body);
    }

    #[test]
    fn a_fallback_link_label_escapes_slack_markup() {
        assert_eq!(
            to_mrkdwn("[Latency > 1 s & <x>](https://e.example/r)"),
            "<https://e.example/r|Latency &gt; 1 s &amp; &lt;x&gt;>"
        );
    }

    #[test]
    fn a_fence_that_cannot_be_refenced_goes_out_as_plain_text() {
        let text = format!("```{}\n**literal**\n```\n", "x".repeat(12000));
        let parts = split(&text, MARKDOWN_MAX);
        assert!(parts.iter().all(|(_, block)| !block));
        assert_eq!(joined(&parts), text);
    }

    #[test]
    fn the_fallback_rewrites_only_markdown_links() {
        let md = "## Done **now**: see [Slack docs](https://docs.slack.dev) ~~old~~\n\n\
                  | a | b |\n| - | - |\n| 2**10 | https://x.example/**/y é*é |";
        let b = bodies(md, "markdown").unwrap();
        assert_eq!(b[0]["blocks"][0]["text"], md);
        assert_eq!(
            b[0]["text"],
            md.replace(
                "[Slack docs](https://docs.slack.dev)",
                "<https://docs.slack.dev|Slack docs>"
            )
        );
    }

    #[test]
    fn the_fallback_leaves_links_in_every_markdown_code_form_alone() {
        for code in [
            "~~~python\nx = [k](https://k.example)\n~~~\n",
            "````md\n```\n[k](https://k.example)\n```\n````\n",
            "``a ` [k](https://k.example) b``",
            "  ```\n[k](https://k.example) in an unclosed fence\n",
        ] {
            assert_eq!(
                to_mrkdwn(&format!("see [docs](https://d.example)\n{code}")),
                format!("see <https://d.example|docs>\n{code}")
            );
        }
    }

    #[test]
    fn a_backtick_run_with_no_closer_is_literal() {
        assert_eq!(
            to_mrkdwn("`` x [l](https://e.example) `"),
            "`` x <https://e.example|l> `"
        );
    }

    #[test]
    fn a_pipe_in_a_fallback_link_url_is_encoded() {
        assert_eq!(
            to_mrkdwn("[q](https://e.example/?a=1|2)"),
            "<https://e.example/?a=1%7C2|q>"
        );
    }

    #[test]
    fn a_cut_fence_is_posted_with_slack_markup_off() {
        let fence = format!(
            "```json\n{{\"k\": \"{}\", \"s\": \"*pending*\"}}\n```\n",
            "v".repeat(13000)
        );
        let b = bodies(&fence, "markdown").unwrap();
        assert!(
            b.iter()
                .all(|m| m["mrkdwn"] == json!(false) && m.len() == 2)
        );
        let back: String = b.iter().map(|m| m["text"].as_str().unwrap()).collect();
        assert_eq!(back, fence);
    }
}
