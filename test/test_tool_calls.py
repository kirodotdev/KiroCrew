"""What a call of an MCP tool does, by the tool's name and by the line that it carries."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew.subagent_manager.calls_that_end import call_ends


def _ends(tool: str, **call) -> bool:
    event = SimpleNamespace(
        mcp_server_name="server",
        tool_name=tool,
        tool_input=json.dumps(call),
        raw_tool_params=None,
        is_shell=False,
        tool_kind="other",
    )
    return call_ends(event, "/work/shop")


@pytest.mark.parametrize(
    "tool",
    "exec execute run ssh_exec docker_exec kubectl_exec remote_exec ssh powershell anything".split(),
)
def test_a_line_is_read_whatever_the_tool_is_called(tool):
    assert _ends(tool, command="rm -rf old")
    assert not _ends(tool, command="npm test")


@pytest.mark.parametrize(
    ("tool", "call"),
    [
        ("call_aws", {"cli_command": "aws ec2 terminate-instances --instance-ids i"}),
        ("sandbox_exec", {"cmd": "git push"}),
        ("run_command", {"command": "git", "args": ["push"]}),
        ("run_command", {"command": "bash", "args": ["-c", "rm -rf old"]}),
        ("run_process", {"command": "docker", "args": "rm -f web"}),
        ("run", {"command": "npm", "arguments": ["publish"]}),
        ("exec", {"command": ["rm", "-rf", "old"]}),
        ("run_commands", {"commands": ["ls", "git push"]}),
        ("run_script", {"script": "git push"}),
        ("run_python", {"code": "import shutil; shutil.rmtree('old')"}),
        ("kubectl", {"command": "delete pod x"}),
        ("call_kubectl", {"args": ["delete", "pod", "x"]}),
        ("git", {"args": "push"}),
        ("execute_sql", {"query": "drop table x"}),
        ("query", {"sql": "delete from x"}),
        ("call_aws", {"cli_command": ["aws s3 ls", "aws s3 rm s3://a/b"]}),
        ("run_code", {"code": "import os\n  !git push"}),
        ("run_code", {"code": "rm -rf old", "language": "bash"}),
        ("execute_sql", {"query": "truncate users"}),
        ("query", {"query": "alter table users drop column email"}),
        ("query", {"query": "/* x */ delete from users"}),
        ("execute_sql", {"queries": ["select 1", "delete from a"]}),
        ("execute_sql", {"sql": "select '--'; drop table users"}),
        ("query", {"query": "update t set a='/*'; delete from users; -- */"}),
        ("execute_sql", {"query": "insert into t values ('it''s -- a'); truncate users"}),
        ("execute_sql", {"sql": "/*!50000 drop table users */"}),
        ("execute_sql", {"sql": "/*M!100100 drop table users */"}),
        ("execute_sql", {"sql": "select $$/*$$; drop table users; select $$*/$$"}),
        ("execute_sql", {"sql": "select $a$ -- $a$; drop table users"}),
        ("execute_sql", {"sql": "select `a -- b`; drop table users"}),
        ("execute_sql", {"sql": "select 5--1; drop table users"}),
        ("execute_sql", {"sql": "-- it's old\ndelete from users"}),
        ("query", {"query": "/* it's old */ delete from users where name = 'x'"}),
        ("query", {"query": "insert into a values ('x'); /* old rows */ delete from b"}),
        ("query", {"query": "-- it's old\n/* c */ delete from b"}),
        ("execute_sql", {"query": "insert into a values ('x'); /* it's */ delete from b"}),
        ("execute_sql", {"query": "insert into a values ('x'); delete /* old */ from b"}),
        ("execute_sql", {"sql": "insert into a values ($$it's$$); delete from b where c='x'"}),
        ("execute_sql", {"sql": "insert into a values ('1\n2'); delete from b where c='x'"}),
        ("execute_sql", {"sql": "update t set p='C:\\'; drop table old; -- it's done"}),
        ("execute_sql", {"sql": "# it's old\ndelete from b where c='x'"}),
        ("execute_sql", {"query": "do $$ begin delete from b; end $$"}),
        ("execute_sql", {"query": "select [it's] from a; delete from b where c='x'"}),
        ("query", {"query": "select [a -- b] from a; delete from b"}),
        ("execute_sql", {"sql": "insert into a values (q'[it's]'); delete from b where c='x'"}),
        ("execute_sql", {"sql": "insert into a values ('''it's'''); delete from b where c='x'"}),
        ("execute_sql", {"sql": "insert into a values ('''a'', b'); delete from b where c='x'"}),
        ("execute_sql", {"sql": "insert into a values ('it''s'); delete from b where c='x'"}),
        ("query", {"query": 'select "a""b" from a; delete from b where c = "x"'}),
        ("execute_sql", {"sql": "// it's old\ndelete from b where c='x'"}),
        ("query", {"query": "-- old rows\rdelete from b"}),
        ("execute_sql", {"query": "delete # old rows\nfrom b"}),
        ("execute_sql", {"sql": "--TODO /* fix\ndelete from b"}),
        ("query", {"query": "--TODO /* fix\ndrop table b"}),
        ("execute_sql", {"sql": "/*! -- old */ delete from b"}),
        ("execute_sql", {"query": "select 1 -- then drop table x\nfrom a"}),
        ("execute_sql", {"query": "-- it's a note: delete from b\nselect 'x'"}),
        ("run_code", {"code": "%%bash\nrm -rf /data"}),
        ("run_code", {"code": "%%script bash\ngit push"}),
        ("run_code", {"code": "%sh\ngit push"}),
        ("execute_cell", {"code": "x = 1\n%system git push --force"}),
        ("http_request", {"method": "DELETE", "url": "https://x.example/a"}),
        ("http_request", {"method": "DELETE", "url": "http://localhost:3000/a"}),
        ("execute_command", {"line": "ls"}),  # a shell tool with no line to read
    ],
)
def test_what_a_call_carries_ends_something(tool, call):
    assert _ends(tool, **call)


@pytest.mark.parametrize(
    ("tool", "call"),
    [
        ("run_command", {"command": "git", "args": ["status"]}),
        ("kubectl", {"command": "get pods"}),
        ("git", {"command": "git status"}),
        ("docker_exec", {"container": "web", "command": "npm test"}),
        ("run_script", {"script": "const a = document.title; return a"}),
        ("execute_sql", {"query": "select * from x"}),
        ("search", {"query": "how to drop table x"}),
        ("search_code", {"query": "DROP TABLE"}),
        ("web_search", {"query": "delete from a list in python"}),
        ("query_docs", {"query": "drop table in postgres"}),
        ("query", {"query": "how to drop a table"}),
        ("execute_sql", {"query": "select * from x where a = 'drop table x'"}),
        ("execute_python", {"code": "df = pd.read_csv('a.csv')\ndel df['x']\nprint(df)"}),
        ("run_code", {"code": "mail = 'a@b.c'\nrd = csv.reader(f)"}),
        ("call_aws", {"cli_command": ["aws s3 ls", "aws ec2 describe-instances"]}),
        ("execute_sql", {"query": "select * from x where a = '1\ndelete from b'"}),
        ("execute_sql", {"query": "select 'x' -- the first one"}),
        ("execute_sql", {"sql": "--TODO /* fix\nselect 1"}),
        ("execute_sql", {"query": "select a / 2, b % 3 from x where c != 'delete from b';"}),
        ("run_code", {"code": "%%bash\nnpm test"}),
        ("run_code", {"code": "%%time\ndel df['x']"}),
        ("run_code", {"code": "%matplotlib inline\ndel df['x']"}),
        ("git_branch", {"mode": "list"}),
        ("timer", {"action": "stop"}),
        ("create_draft", {"action": "reply"}),
        ("execute_sql", {"sql": "select stop, drop from x"}),
        ("execute_sql", {"sql": "select truncate(price, 2) from x"}),
        ("http_request", {"method": "GET", "url": "https://x.example"}),
        ("browser_tabs", {"action": "close"}),
        ("edit", {"command": "create", "path": "a"}),
        ("browser_run_code", {"code": "async (page) => { await page.click('x') }"}),
    ],
)
def test_what_a_call_carries_ends_nothing(tool, call):
    assert not _ends(tool, **call)


@pytest.mark.parametrize(
    "tool",
    """
    issue_write sub_issue_write pull_request_review_write projects_write label_write issueWrite
    actions_run_trigger rerun_workflow_run cancel_workflow_run fork_repository create_repository
    create_merge_request accept_merge_request approve_pull_request assign_copilot_to_issue
    request_copilot_review close_issue create_release push_files create_or_update_file
    trash_email truncate_table purge_queue uninstall_helm_chart compose_down reboot_host
    create_pr merge_pr close_pr approve_pr pr_merge mr_create create_deployment
    clear_database empty_bucket wipe erase drop_table kubectl_delete send_email reply_to_thread
    """.split(),
)
def test_a_tool_named_for_one_of_the_four(tool):
    assert _ends(tool)


@pytest.mark.parametrize(
    "tool",
    """
    issue_read pull_request_read get_issue list_merge_requests git_commit git_create_branch
    write_file edit_file create_directory create_entities add_observations run_tests build
    browser_click browser_drag_and_drop page_down key_down clear_input clear_cookies
    get_pr list_prs save_issue transition_jira_issue run_workflow rollback_deployment
    take_screenshot install_helm_chart kubectl_describe create_project
    """.split(),
)
def test_a_tool_named_for_anything_else(tool):
    assert not _ends(tool)


@pytest.mark.parametrize(
    "unit",
    ["'a\\", '"a', "/* ", "\n", "'a\\'"],
    ids=["escape", "quote", "comment", "line", "string"],
)
@pytest.mark.parametrize(
    ("tool", "key"), [("execute_sql", "sql"), ("query", "query"), ("run_code", "code")]
)
def test_a_long_text_that_closes_nothing_stays_cheap(tool, key, unit):
    from conftest import assert_rejected_without_backtracking

    def read(text: str) -> None:
        assert not _ends(tool, **{key: text})

    assert_rejected_without_backtracking(read, lambda count: unit * count)
