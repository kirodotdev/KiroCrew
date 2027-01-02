//! The tool list (same names, schemas and text as the Python server) and the
//! argument checks the Python server got from its Guard middleware and pydantic.

use serde_json::{Map, Value, json};

pub const AUDIENCE: &str = "io.kirocrew/audience";
pub const MODEL: &str = "model";
pub const HARNESS: &str = "harness";
pub const UI: &str = "ui";

#[derive(Clone, Copy, PartialEq)]
pub enum Ty {
    Str,
    Int,
    Bool,
}

pub struct Param {
    pub name: &'static str,
    pub title: &'static str,
    pub ty: Ty,
    pub default: Option<Value>,
}

pub struct ToolDef {
    pub name: &'static str,
    pub description: String,
    pub params: Vec<Param>,
    pub audience: &'static str,
}

fn p(name: &'static str, title: &'static str) -> Param {
    Param {
        name,
        title,
        ty: Ty::Str,
        default: None,
    }
}

fn opt(name: &'static str, title: &'static str, ty: Ty, default: Value) -> Param {
    Param {
        name,
        title,
        ty,
        default: Some(default),
    }
}

fn model(name: &'static str, description: impl Into<String>, params: Vec<Param>) -> ToolDef {
    ToolDef {
        name,
        description: description.into(),
        params,
        audience: MODEL,
    }
}

const FMT_HELP: &str = " format: markdown (default; standard Markdown, tables render) or mrkdwn \
                        (Slack's classic text).";

fn fmt() -> Param {
    opt("format", "Format", Ty::Str, json!("markdown"))
}

/// The tools in the Python server's registration order.
pub fn catalog(reply_only: bool, file_max: u64, real: bool, has_assistant: bool) -> Vec<ToolDef> {
    let conv = || p("conversation", "Conversation");
    let mut out = vec![
        model(
            "send_message",
            format!(
                "Post a new top-level message in a Slack conversation.{}",
                if reply_only {
                    " Only where a person wrote."
                } else {
                    ""
                }
            ) + FMT_HELP,
            vec![conv(), p("text", "Text"), fmt()],
        ),
        model(
            "reply_in_thread",
            "Reply in a Slack thread. thread_id is the id of the thread's top-level message; \
             passing a top-level message that has no thread yet opens one under it."
                .to_string()
                + FMT_HELP,
            vec![
                conv(),
                p("thread_id", "Thread Id"),
                p("text", "Text"),
                fmt(),
            ],
        ),
        model(
            "update_message",
            "Edit a message this bot posted.".to_string() + FMT_HELP,
            vec![
                conv(),
                p("message_id", "Message Id"),
                p("text", "Text"),
                fmt(),
            ],
        ),
        model(
            "add_reaction",
            "Add an emoji reaction to a message. emoji is the name without colons, e.g. 'eyes'.",
            vec![conv(), p("message_id", "Message Id"), p("emoji", "Emoji")],
        ),
        model(
            "read_history",
            "Read the latest top-level messages of a Slack conversation, newest first.",
            vec![conv(), opt("limit", "Limit", Ty::Int, json!(20))],
        ),
        model(
            "read_thread",
            "Read the messages of one Slack thread, oldest first.",
            vec![
                conv(),
                p("thread_id", "Thread Id"),
                opt("limit", "Limit", Ty::Int, json!(50)),
            ],
        ),
        model(
            "upload_file",
            format!(
                "Upload a file into a Slack conversation, or into a thread when thread_id \
                 is given. path is relative to your work dir, or absolute under the outbox or the \
                 workspace. Kiro Crew's file_send check runs first; at most {file_max} bytes. \
                 comment is the post's text, standard Markdown up to 12,000 characters. \
                 message_id is the post's id, for update_message; null means the file was posted but \
                 Slack did not give the id in time, so its comment shows as plain text; do not upload \
                 it again."
            ),
            vec![
                conv(),
                p("path", "Path"),
                opt("thread_id", "Thread Id", Ty::Str, json!("")),
                opt("title", "Title", Ty::Str, json!("")),
                opt("comment", "Comment", Ty::Str, json!("")),
            ],
        ),
        model(
            "download_file",
            format!(
                "Download a file a person posted (the id on its (file) line) into your \
                 work dir's received/ folder; returns the local path. At most {file_max} bytes."
            ),
            vec![p("file_id", "File Id")],
        ),
    ];
    if has_assistant {
        out.push(model(
            "set_session_status",
            "Show this Slack agent session's state and, optionally, rename it. \
             status: processing (working; Slack shows Stop), suspended (waiting on a \
             person) or active (idle). thread_id is the session's thread; empty for a DM's \
             own session.",
            vec![
                conv(),
                p("thread_id", "Thread Id"),
                p("status", "Status"),
                opt("title", "Title", Ty::Str, json!("")),
            ],
        ));
    }
    if !real {
        out.push(model(
            "search",
            "Search Slack messages the workspace lets this bot search.",
            vec![
                p("query", "Query"),
                opt("limit", "Limit", Ty::Int, json!(20)),
            ],
        ));
    }
    out.push(ToolDef {
        name: "set_posting",
        description: "Kiro Crew only: whether this bot may use the channel now.".into(),
        params: vec![Param {
            name: "allowed",
            title: "Allowed",
            ty: Ty::Bool,
            default: None,
        }],
        audience: HARNESS,
    });
    out.push(ToolDef {
        name: "post_private_line",
        description: "Kiro Crew only: write one line that only one person sees.".into(),
        params: vec![
            conv(),
            p("text", "Text"),
            opt("user", "User", Ty::Str, json!("")),
            opt("thread_id", "Thread Id", Ty::Str, json!("")),
        ],
        audience: UI,
    });
    out
}

impl ToolDef {
    /// The wire form, as pydantic wrote it for the Python server.
    pub fn wire(&self) -> Value {
        let mut props = Map::new();
        let mut required = Vec::new();
        for prm in &self.params {
            let mut sch = Map::new();
            if let Some(d) = &prm.default {
                sch.insert("default".into(), d.clone());
            } else {
                required.push(json!(prm.name));
            }
            sch.insert("title".into(), json!(prm.title));
            sch.insert(
                "type".into(),
                json!(match prm.ty {
                    Ty::Int => "integer",
                    Ty::Bool => "boolean",
                    Ty::Str => "string",
                }),
            );
            props.insert(prm.name.into(), Value::Object(sch));
        }
        let mut input = Map::new();
        input.insert("properties".into(), Value::Object(props));
        if !required.is_empty() {
            input.insert("required".into(), Value::Array(required));
        }
        input.insert("type".into(), json!("object"));
        input.insert("title".into(), json!(format!("{}Arguments", self.name)));
        let mut tool = Map::new();
        if self.audience != MODEL {
            tool.insert("_meta".into(), json!({AUDIENCE: self.audience}));
        }
        tool.insert("description".into(), json!(self.description));
        tool.insert("inputSchema".into(), Value::Object(input));
        tool.insert("name".into(), json!(self.name));
        tool.insert(
            "outputSchema".into(),
            json!({"type": "object", "additionalProperties": true, "title": format!("{}DictOutput", self.name)}),
        );
        Value::Object(tool)
    }

    /// The Guard's refusal of an argument the tool does not declare, if any.
    pub fn unknown_args(&self, args: &Map<String, Value>) -> Option<String> {
        let mut unknown: Vec<&str> = args
            .keys()
            .map(String::as_str)
            .filter(|k| !self.params.iter().any(|p| p.name == *k))
            .collect();
        if unknown.is_empty() {
            return None;
        }
        unknown.sort();
        let mut known: Vec<&str> = self.params.iter().map(|p| p.name).collect();
        known.sort();
        let takes = if known.is_empty() {
            "no arguments".to_string()
        } else {
            known.join(", ")
        };
        Some(format!(
            "{} does not take {}; it takes {takes}",
            self.name,
            unknown.join(", ")
        ))
    }

    /// Arguments with defaults filled, checked against the types (pydantic lax mode).
    pub fn bind(&self, args: &Map<String, Value>) -> Result<Map<String, Value>, String> {
        let mut out = Map::new();
        let mut errors = Vec::new();
        for prm in &self.params {
            match (args.get(prm.name), &prm.default) {
                (None, Some(d)) => {
                    out.insert(prm.name.into(), d.clone());
                }
                (None, None) => {
                    errors.push(format!("{}\n  Field required [type=missing]", prm.name))
                }
                (Some(v), _) => match (prm.ty, v) {
                    (Ty::Str, Value::String(_)) => {
                        out.insert(prm.name.into(), v.clone());
                    }
                    (Ty::Int, Value::Number(n)) if n.as_i64().is_some() => {
                        out.insert(prm.name.into(), v.clone());
                    }
                    (Ty::Int, Value::Number(n)) if n.as_f64().is_some_and(|f| f.fract() == 0.0) => {
                        out.insert(prm.name.into(), json!(n.as_f64().unwrap_or(0.0) as i64));
                    }
                    (Ty::Int, Value::String(s)) if s.trim().parse::<i64>().is_ok() => {
                        out.insert(prm.name.into(), json!(s.trim().parse::<i64>().unwrap_or(0)));
                    }
                    (Ty::Bool, Value::Bool(_)) => {
                        out.insert(prm.name.into(), v.clone());
                    }
                    (Ty::Bool, Value::String(s)) if matches!(s.as_str(), "true" | "false") => {
                        out.insert(prm.name.into(), json!(s == "true"));
                    }
                    (Ty::Bool, _) => errors.push(format!(
                        "{}\n  Input should be a valid boolean [type=bool_type]",
                        prm.name
                    )),
                    (Ty::Str, _) => errors.push(format!(
                        "{}\n  Input should be a valid string [type=string_type]",
                        prm.name
                    )),
                    (Ty::Int, _) => errors.push(format!(
                        "{}\n  Input should be a valid integer [type=int_type]",
                        prm.name
                    )),
                },
            }
        }
        if errors.is_empty() {
            Ok(out)
        } else {
            Err(format!(
                "{} validation error{} for {}Arguments\n{}",
                errors.len(),
                if errors.len() == 1 { "" } else { "s" },
                self.name,
                errors.join("\n")
            ))
        }
    }
}
