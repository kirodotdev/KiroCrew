"""A support bundle redacts a credential kept under a name the shared table does not list.

The shared redaction reads a credential under a name its table lists, matched by
equality, so a value under a custom header, in an MCP server's ``env`` or
``headers``, under an upper-case variable such as ``ACME_CLIENT_KEY``, under a
member such as ``"bot_token"`` or in the ``key`` URL parameter reached the zip as
written. The bundle is meant for a public issue, so ``diagnostics._scrub_bundle``
redacts those values as well, and ordinary lower-case log fields and an Identifier
such as an AWS access key ID stay readable.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import string
import zipfile

import pytest
from denied_commands_security_helpers import _interpreter_work, _linear_work
from test_diagnostics import _isolate

from conftest import assert_rejected_without_backtracking
from kiro_crew import diagnostics
from kiro_crew.testing.synthetic_credentials import github_classic, synth

_V = [synth(20, seed=seed) for seed in range(1, 162)]


def _unchanged(text: str) -> tuple[str, int]:
    return text, 0


def _last_value(text: str) -> tuple[str, int]:
    """The last name's value, the rest of the line, replaced."""
    return text[:-2] + "[REDACTED]", 1


def _open_env(text: str) -> tuple[str, int]:
    """An env object, replaced after its ``{`` to its record end, but for the blanks there."""
    return '"env": {[REDACTED]' + text[len(text.rstrip()) :], 1


_PIN = "9" + synth(19, string.digits, seed=41)
_PIN_ITEM = "9" + synth(19, string.digits, seed=47)
_HEX = [synth(n, string.digits + "abcdef", seed=seed) for n, seed in ((64, 42), (40, 43))]
_KEY_ID = "AKIA" + synth(16, string.ascii_uppercase + string.digits, seed=40)
_ARN = "arn:aws:iam::123456789012:role/acme-reader"
# An MCP server's settings as a chat log holds them: a JSON string inside a JSON line.
_NESTED = json.dumps({"text": json.dumps({"env": {"ACME_PIN": 'a"b\\%s' % _V[15]}})})
# A value ending in ( where its JSON string ends.
_CALL_AT_STRING_END = json.dumps({"text": "ACME_DB_PASSWORD=%s(" % _V[40], "user": "bob"})
_RECORD = '{"text": "x\\nACME_TOKEN=%s", "ts": 1, "next": "data"}' % _V[73]
# A webhook's capability URL, which the shared classifier reads whole as an Identifier.
_HOOK = [synth(7, string.ascii_lowercase + string.digits, seed=seed) for seed in (45, 46)]
_HOOK_URL = "https://hooks.zapier.com/hooks/catch/1/%s/"
# A codex MCP config read into a chat log: a TOML env table and a header table.
_CODEX = (
    '[mcp_servers.acme]\ncommand = "npx"\nenv = { "ACME_PIN" = "%s" }\n'
    'http_headers = { "X-Acme-Key" = "%s" }\n'
)
# A member whose quoted value is cut off where its JSON string ends.
_CUT = '{"text": "x\\t\'bot_token\': \'%s", "ts": 1}' % _V[96]
# A list of numbers after a quoted upper-case name.
_LISTED = '{"properties": {"x_token": {"type": "string"}}, "ACME_TOKEN": [1, 2]}'


def _php(value: object) -> str:
    """JSON as PHP's json_encode writes it by default: every / escaped as \\/."""
    return json.dumps(value).replace("/", "\\/")


_KEY_URL = "https://x.example/v1?key=ab/%s&alt=json"

#: Each line, and the synthetic values it carries.
_SEEDED = (
    (f"X-Custom-Auth: Token {_V[0]}", _V[:1]),
    ('{"headers": {"X-Acme-Key": "%s"}}' % _V[1], _V[1:2]),
    (
        "mcp server: {'command': 'npx', 'env': {'FOO_SERVICE_KEY': '%s', 'DB_PASS': '%s'}}"
        % (_V[2], _V[3]),
        _V[2:4],
    ),
    (f"export ACME_CLIENT_KEY={_V[4]}", _V[4:5]),
    (f"ACME_PORTAL_CREDENTIAL: {_V[5]}", _V[5:6]),
    ('{"passphrase": "%s", "max_tokens": 4096}' % _V[6], _V[6:7]),
    ('{"bot_token": "%s"}' % _V[7], _V[7:8]),
    ("{'signing_secret': '%s'}" % _V[8], _V[8:9]),
    (f"GET https://api.example.com/v1/items?key={_V[9]}&alt=json", _V[9:10]),
    # A chat log holds a file the agent read as one JSON string: escaped newlines.
    (
        '{"type": "tool_result", "text": "DB_PASS=%s\\nACME_PORTAL_CREDENTIAL=%s\\n"}'
        % (_V[10], _V[11]),
        _V[10:12],
    ),
    # A brace, or the other quote character, inside a value does not end it.
    ('{"command": "npx", "env": {"ACME_PIN": "ab}%s"}}' % _V[12], _V[12:13]),
    ("{'env': {'ACME_PIN': \"it's %s\"}}" % _V[13], _V[13:14]),
    # The shared Bearer rule counts this value; the header rule must not count it again.
    (f"X-Custom-Token: Bearer {_V[14]}", _V[14:15]),
    # A quote or a backslash escaped inside a value one string deep does not end it.
    (_NESTED, _V[15:16]),
    (
        json.dumps({"text": json.dumps({"ACME_PASSWORD": _V[16] + "\\", "DB_PASS": _V[20]})}),
        [_V[16], _V[20]],
    ),
    ('{"acme-bot_token": "%s"}' % _V[17], _V[17:18]),
    ('{"pin_token":%s,"page":2}' % _PIN, [_PIN]),
    ('{"env": {"AWS_ACCESS_KEY_ID": "%s", "ACME_PIN": "%s"}}' % (_KEY_ID, _V[19]), _V[19:20]),
    # An env object that holds an Identifier between two values: the values go.
    (
        "{'env': {'ACME_PIN': '%s', 'AWS_ACCESS_KEY_ID': '%s', 'ACME_HOST': '%s'}}"
        % (_V[155], _KEY_ID, _V[156]),
        _V[155:157],
    ),
    # A member-shaped pair inside a member's string value is part of that value.
    (
        '{"env": {"ROLE_MAP": "{\'%s\': \'arn:aws:iam::123456789012:role/x\'}"}}' % _V[159],
        _V[159:160],
    ),
    # A hex secret is read as a Git object name only when no credential name labels it.
    (f"ACME_WEBHOOK_SECRET={_HEX[0]}", _HEX[:1]),
    ('{"env": {"GITHUB_CLIENT_SECRET": "%s"}}' % _HEX[1], _HEX[1:]),
    # The shared rule takes this value up to the colon; the rest goes, counted once.
    ('{"api_token": "%s:%s"}' % (_V[21], _V[22]), _V[22:23]),
    # Python's repr: a bytes value, and JSON written inside a Python string.
    (repr({"X-Acme-Key": _V[23].encode()}), _V[23:24]),
    (repr({"text": json.dumps({"env": {"ACME_PIN": 'ab"c' + _V[24]}})}), _V[24:25]),
    # A header after an escaped newline in a JSON string; a nested object in an env object.
    (
        json.dumps({"text": "HTTP/1.1 200\nX-Acme-Token: %s\nHost: h\n" % _V[25], "ts": 1}),
        _V[25:26],
    ),
    ('{"env": {"OPTS": {"retries": 2}, "ACME_PIN": "%s"}}' % _V[26], _V[26:27]),
    # The shared table takes the token and leaves the rest; a bytes value in an env object;
    # a header line that ends where its JSON string ends.
    (f"ACME_DEPLOY_TOKEN={github_classic(seed=7)}.{_V[27]}", _V[27:28]),
    ("{'env': {'ACME_PIN': b'%s'}}" % _V[28], _V[28:29]),
    ('{"text": "X-Acme-Key: %s", "ts": 1}' % _V[29], _V[29:30]),
    (f"X-Acme-Auth: {github_classic(seed=8)} {_V[30]}", _V[30:31]),
    (json.dumps({"text": 'X-Acme-Auth: Sig keyId="k1",signature="%s"' % _V[31]}), _V[31:32]),
    (repr({"text": "X-Acme-Key: " + _V[32], "ts": 1}), _V[32:33]),
    # A header value that opens with a quoted piece; a header map holding a list per header.
    (f'X-Acme-Auth: "k1",signature="{_V[33]}"', _V[33:34]),
    ('{"headers": {"X-Acme-Key": ["%s"]}, "ok": true}' % _V[34], _V[34:35]),
    # A string inside a call or a tuple; a list of values in an env object.
    (repr({"ACME_TOKEN": (_V[35],)}), _V[35:36]),
    ('{"env": {"ACME_PINS": ["%s"]}, "ok": true}' % _V[36], _V[36:37]),
    # A password that ends in $ inside a JSON string; an auth tuple, replaced whole.
    (json.dumps({"text": "ACME_DB_PASSWORD=%s$" % _V[37], "ts": 1}), _V[37:38]),
    (repr({"ACME_AUTH": ("svc-user", _V[38])}), _V[38:39]),
    # A value holding strings, read whole however it is written: a call with a dotted name
    # and a bytes value, an expression, a keyword, a list argument, a shell $'...' string;
    # after a quoted name, a bytes tuple and a tuple with a bare item first.
    (f'ACME_TOKEN = base64.b64decode(b"{_V[39]}")', _V[39:40]),
    (f'ACME_TOKEN = decode("{_V[41]}" + suffix)', _V[41:42]),
    (repr({"ACME_TOKEN": (_V[42].encode(),)}), _V[42:43]),
    (f'ACME_TOKEN = Secret(value="{_V[43]}")', _V[43:44]),
    (repr({"ACME_AUTH": (None, _V[45])}), _V[45:46]),
    (f'ACME_PASSWORD = HTTPBasicAuth(user, "{_V[46]}")', _V[46:47]),
    (f'ACME_TOKEN = Secret("a", ["{_V[47]}"])', _V[47:48]),
    (f"ACME_API_KEY=$'{_V[44]}' next", _V[44:45]),
    # An escaped backslash and an escaped letter inside a value in a JSON string, and a
    # backslash before a t.
    (json.dumps({"text": "ACME_CLIENT_KEY=a\\b\u00e4" + _V[49], "ts": 1}), _V[49:50]),
    (json.dumps({"text": "ACME_DB_PASSWORD=x9\\t" + _V[51], "ts": 1}), _V[51:52]),
    # A list value holding an object, a tuple in an env object, a nested list, an index.
    (
        '{"headers": {"X-Acme-Key": ["%s", {"n": 1}, "%s"]}, "ok": true}' % (_V[52], _V[53]),
        _V[52:54],
    ),
    (repr({"env": {"ACME_PIN": (_V[54], _V[55])}}), _V[54:56]),
    ('{"env": {"ACME_PINS": [["%s"]]}, "ok": true}' % _V[56], _V[56:57]),
    (f'ACME_TOKEN = cfg["{_V[57]}"]', _V[57:58]),
    # A list value that holds a credential name is replaced whole.
    (repr({"ACME_TOKEN": [_V[58], {"DB_PASS": _V[59].encode()}]}), _V[58:60]),
    # A TOML inline env table; Make's :=; a variable on its own line whose value holds blanks.
    ('env = { "ACME_PIN" = "%s" }' % _V[60], _V[60:61]),
    (f"ACME_DEPLOY_TOKEN := {_V[61]}", _V[61:62]),
    (f"ACME_PASSPHRASE=correct horse {_V[62]}", _V[62:63]),
    # A call closed inside its JSON string.
    (json.dumps({"text": "ACME_API_KEY=%s(KEY)" % _V[48], "level": "info"}), _V[48:49]),
    (_CALL_AT_STRING_END, _V[40:41]),
    # An escaped newline inside an inner string, one a JSON string decodes to a backslash
    # and an n, and any on a plain line do not end the value.
    (f"export ACME_SECRET=$'line1\\n{_V[63]}' next", _V[63:64]),
    (f"it's X-Acme-Key: ab\\n{_V[76]}", _V[76:77]),
    (f"ACME_TOKEN=('a\\n{_V[64]}', 'c')", _V[64:65]),
    ('{"text": "x\\nACME_CLIENT_KEY=a\\\\n%s", "ts": 1}' % _V[65], _V[65:66]),
    (f"ACME_DB_PASSWORD=x9\\n{_V[66]}", _V[66:67]),
    # A variable at the start of a JSON string, with a value that holds blanks.
    (
        '{"type": "tool_result", "text": "ACME_PASSPHRASE=correct horse %s\\nOTHER=1"}' % _V[67],
        _V[67:68],
    ),
    # A value that opens a bracket or a brace, also YAML's flow list and inside a JSON string.
    (f"DB_PASSWORD={{{_V[68]}", _V[68:69]),
    (f"ACME_CLIENT_SECRET=[{_V[69]}]", _V[69:70]),
    (f"ACME_TOKEN: [tok1, {_V[70]}]", _V[70:71]),
    ('{"text": "DB_PASSWORD=[%s\\nB=1"}' % _V[71], _V[71:72]),
    (f"ACME_TOKEN:=[{_V[72]}]", _V[72:73]),
    # A value at the end of its JSON string, with more of the record after it.
    (_RECORD, _V[73:74]),
    # An expression after the name is one value.
    (f'ACME_TOKEN = x or "{_V[74]}"', _V[74:75]),
    (f'ACME_TOKEN = os.environ.get("ACME_TOKEN") or "{_V[75]}"', _V[75:76]),
    # Prose with an apostrophe before the name; a shell's '\'' and '"'"' in a '...' string.
    (f"2026-12-21 WARNING x: Couldn't refresh, ACME_AUTH=('svc', '{_V[77]}')", _V[77:78]),
    (f"Couldn't refresh, ACME_TOKEN=['a', '{_V[78]}']", _V[78:79]),
    (f"Error: can't auth X-Acme-Token: ('u', '{_V[79]}')", _V[79:80]),
    (f"+ sh -c 'export ACME_TOKEN='\\''{_V[80]}'\\'''", _V[80:81]),
    (f"+ sh -c 'export ACME_TOKEN='\"'\"'{_V[81]}'\"'\"''", _V[81:82]),
    # An inner string that ends where its JSON string ends, after an escaped backslash.
    ('{"text": "say \\"hi ACME_TOKEN=%s C:\\\\Users\\\\", "ts": 1}' % _V[82], _V[82:83]),
    # A member after an escaped newline or tab, and one with a bytes prefix.
    (json.dumps({"text": "S = {\n\t'signing_secret': '%s',\n}" % _V[83]}), _V[83:84]),
    (json.dumps({"text": "x\n'acme_bot_token': '%s'" % _V[84]}), _V[84:85]),
    ("{b'acme_bot_token': b'%s'}" % _V[85], _V[85:86]),
    # A URL under a credential name, or in an env object, is the credential.
    ('{"env": {"WEBHOOK_URL": "%s"}}' % (_HOOK_URL % _HOOK[0]), _HOOK[:1]),
    ("ACME_WEBHOOK_SECRET=" + _HOOK_URL % _HOOK[1], _HOOK[1:]),
    # Ruby, PHP and Perl hash dumps write => after a quoted name; == compares.
    ('ruby: {"PATH"=>"/usr/bin", "ACME_API_KEY"=>"%s"}' % _V[86], _V[86:87]),
    ("$cfg = array('acme_bot_token' => '%s');" % _V[87], _V[87:88]),
    ('$VAR1 = { "X-Acme-Key" => "%s" };' % _V[88], _V[88:89]),
    # TOML writes = after a header or a member, and a *_headers table holds headers.
    (json.dumps({"text": _CODEX % (_V[89], _V[90])}), _V[89:91]),
    ('http_headers = { "X-Acme-Key" = "%s" }' % _V[91], _V[91:92]),
    (json.dumps({"text": '[mcp_servers.x.headers]\n"X-Acme-Key" = "%s"' % _V[92]}), _V[92:93]),
    ('X-Acme-Key = "%s"' % _V[93], _V[93:94]),
    ('"extra_headers": {"Acme-Key": "%s"}' % _V[94], _V[94:95]),
    ('"acme_bot_token" = "%s"' % _V[95], _V[95:96]),
    (_CUT, _V[96:97]),
    # An env object inside a JSON string before a real one; a headers object nested in an
    # env object.
    ('{"msg": "invalid env: {", "env": {"ACME_PIN": "%s"}}' % _V[97], _V[97:98]),
    ('{"env": {"OPTS": {"headers": {"Acme-Key": "%s"}}}, "ok": 1}' % _V[98], _V[98:99]),
    # An escaped or a word-initial apostrophe before a value.
    (repr({"text": "# Don't commit\nCFG = {\"ACME_AUTH\": ('svc', '%s')}\n" % _V[99]}), _V[99:100]),
    ("In the '90s we set \"ACME_AUTH\": ('svc', '%s')" % _V[100], _V[100:101]),
    # A name with leading underscores; a value that starts with =; an escaped tab beside
    # the separator.
    (f'_ACME_API_KEY = "{_V[101]}"', _V[101:102]),
    (f"DB_PASSWORD=={_V[102]}", _V[102:103]),
    (
        json.dumps({"text": "ACME_DB_PASSWORD\t= %s\nACME_API_KEY =\t%s" % (_V[103], _V[104])}),
        _V[103:105],
    ),
    # After a quoted name, a value that is more than one item is replaced whole.
    (f'HEADERS = {{"X-Acme-Key": os.environ.get("ACME_KEY") or "{_V[105]}"}}', _V[105:106]),
    ('{"bot_token": "a" if prod else "%s"}' % _V[106], _V[106:107]),
    (f'"X-Acme-Auth": Token {_V[107]}', _V[107:108]),
    (f'"ACME_PASSPHRASE": correct horse {_V[108]}', _V[108:109]),
    (json.dumps({"text": '"ACME_PASSPHRASE": correct horse %s\nB: 1' % _V[109]}), _V[109:110]),
    # A stray quote before an env or headers object in a file a chat log holds: a
    # docstring quoting a word, a quote character, inches, a quoted message.
    (
        json.dumps(
            {
                "text": '"""Client for the "acme" API."""\nimport requests\n\n'
                'headers = {"Acme-Key": "%s"}\n' % _V[110]
            }
        ),
        _V[110:111],
    ),
    (json.dumps({"text": 'QUOTE = \'"\'\nheaders = {"Acme-Key": "%s"}\n' % _V[111]}), _V[111:112]),
    (
        json.dumps(
            {
                "text": 'title: 12" display\nenv: {ACME_HOST: "%s", ACME_PIN: "%s"}\n'
                % tuple(_V[112:114])
            }
        ),
        _V[112:114],
    ),
    (json.dumps({"msg": 'Invalid value "env: {"ACME_PIN": "%s"}"' % _V[114]}), _V[114:115]),
    (
        json.dumps(
            {
                "text": '"""Client for the "acme" API."""\n'
                "headers = {'X-Trace': \"%s\", 'Acme-Key': \"%s\"}\n" % tuple(_V[115:117])
            }
        ),
        _V[115:117],
    ),
    # A quote pair on an earlier line of that file, before a name.
    (
        json.dumps(
            {
                "type": "text",
                "text": '# Usage: run "make".\n'
                'ACME_API_KEY = os.environ.get("ACME_API_KEY", "%s")\n' % _V[117],
            }
        ),
        _V[117:118],
    ),
    (
        json.dumps(
            {"text": '"""Client for the "acme" API."""\nACME_AUTH = ("svc", "%s")\n' % _V[118]}
        ),
        _V[118:119],
    ),
    (
        json.dumps({"text": 'echo "done".\nACME_TOKEN = config.get("acme", "%s")\n' % _V[119]}),
        _V[119:120],
    ),
    (
        json.dumps({"text": '// Reads "X".\nACME_SECRET = "Bearer " + "%s"\n' % _V[120]}),
        _V[120:121],
    ),
    # A value that spans lines of that file is still read whole.
    (
        json.dumps(
            {"text": 'ACME_PRIVATE_KEY="-----BEGIN-----\nline\n%s\n-----END-----"\nB=1\n' % _V[121]}
        ),
        _V[121:122],
    ),
    # An escaped tab beside an object's separator or after a member's colon in a list; an
    # underscore and a dot in a header name; Go's and HTML's escaped & before key=.
    (json.dumps({"text": 'env\t= { "ACME_PIN" = "%s" }' % _V[18]}), _V[18:19]),
    (json.dumps({"text": '{"bot_token": [{"a":\t"%s"}]}' % _V[50]}), _V[50:51]),
    (f"X-Acme_Client.Key: {_V[122]}", _V[122:123]),
    ('{"url": "https://h.example/v1?alt=json\\u0026key=%s\\u0026q=1"}' % _V[123], _V[123:124]),
    ('<a href="https://h.example/v1?alt=json&amp;key=%s">' % _V[124], _V[124:125]),
    # A key= value holds every escape or character reference that decodes to something
    # other than a blank, &, # or a quote: \/ one and two strings deep, \u002F, &#43;;
    # and key= follows HTML's numeric &.
    (_php({"url": _KEY_URL % _V[125]}), _V[125:126]),
    (_php({"text": _php({"url": _KEY_URL % _V[126]})}), _V[126:127]),
    ('{"url": "https://x.example/v1?key=ab\\u002F%s&alt=json"}' % _V[127], _V[127:128]),
    ('<a href="https://h.example/v1?alt=json&amp;key=ab&#43;%s">' % _V[128], _V[128:129]),
    ('<a href="https://h.example/v1?alt=json&#38;key=%s">' % _V[129], _V[129:130]),
    ('<a href="https://h.example/v1?alt=json&#x26;key=%s">' % _V[130], _V[130:131]),
    # A quoted name is read whole to its closing quote: a blank, an escape, the other
    # quote, more than 64 characters; also a header's, and a list after a name.
    ('{"Acme bot_token": "%s"}' % _V[131], _V[131:132]),
    (json.dumps({"caf\u00e9_bot_token": _V[132]}), _V[132:133]),
    ('{"Bob\'s bot_token": "%s"}' % _V[133], _V[133:134]),
    ('{"acme_%s_bot_token": "%s"}' % ("x" * 64, _V[134]), _V[134:135]),
    ('{"X-Acme\\u002BKey": "%s"}' % _V[135], _V[135:136]),
    ('{"X-Acme\\u0026Co-Token": "%s"}' % _V[136], _V[136:137]),
    ('{"pin_token": [%s]}' % _PIN_ITEM, [_PIN_ITEM]),
    # A quoted span of one kind that holds a member in the other kind and ends in a
    # credential suffix does not hide that member, and a name that holds such a member
    # is still read (the WARN line's last word is its value).
    ('{\'a "bot_token": "%s" b_token\': 1}' % _V[137], _V[137:138]),
    ('WARN \'config {"bot_token": "%s"} has no acme_token\': skipping' % _V[138], _V[138:139]),
    ("{'{\"scope\": \"repo\"}_token': '%s'}" % _V[139], _V[139:140]),
    ("{\"'a_token'='b_passwd\": \"x', %s\"}" % _V[140], _V[140:141]),
    (_LISTED, []),
    # An unquoted name of any length; a value on the line after a quoted name's separator,
    # past a raw newline, a CRLF or an escaped newline.
    (
        "MY_COMPANY_SERVICE_PRODUCTION_DEPLOYMENT_US_EAST_1_DATABASE_PRIMARY_CLIENT_KEY=" + _V[141],
        _V[141:142],
    ),
    ("X-%s-Key: %s" % ("a" * 70, _V[142]), _V[142:143]),
    ('{"%s_headers": {"Foo": "%s"}}' % ("b" * 70, _V[143]), _V[143:144]),
    ('{\n  "bot_token":\n    "%s"\n}' % _V[144], _V[144:145]),
    ('{\r\n  "bot_token":\r\n    "%s"\r\n}' % _V[145], _V[145:146]),
    (json.dumps({"text": '{\n  "bot_token":\n    "%s"\n}' % _V[146]}), _V[146:147]),
    # A name with an empty value before an escaped line break.
    (json.dumps({"text": "ACME_API_KEY=\nACME_SECRET=%s\n" % _V[147]}), _V[147:148]),
    # A value on the line after a name that follows an object; a triple-quoted value on
    # the next lines; a line break before a quoted name's colon.
    ('{"env": {"FOO": "x"}, "bot_token":\n  "%s"}' % _V[148], _V[148:149]),
    ('"passphrase" = """\n%s\n"""' % _V[149], _V[149:150]),
    ('{"bot_token"\n  : "%s"}' % _V[150], _V[150:151]),
    # A shared header rule's value before such a name; an escaped quote in a """ value.
    ('{"Cookie": "a=b", "bot_token":\n"%s"}' % _V[151], _V[151:152]),
    ('Authorization: Basic x "X-Acme-Key":\n"%s"' % _V[152], _V[152:153]),
    ('"passphrase" = """a\\"""\n%s\n"""' % _V[153], _V[153:154]),
    ('ACME_TOKEN = """a\\"""\n%s\n"""' % _V[154], _V[154:155]),
    # A shared token rule's name inside a header value, before one whose value is on the
    # next line: the shared rules read past the header value, as diagnostics._scrub does.
    ("Cookie: a=1; session_token=\nid_token: %s" % _V[157], _V[157:158]),
    ("Cookie: mc_token=\nmc_token = %s" % _V[158], _V[158:159]),
    # A headers object that runs past its line.
    ('"headers": {"Accept": "text/plain",\n "Api-Token": "%s"}' % _V[160], _V[160:]),
)

_ORDINARY = (
    "pool_key=a1b2c3 cache_key=d4e5f6 the API key was rotated",
    '{"max_tokens": 4096, "page": 2}',
    "if ACME_TOKEN == expected:",
    'if "bot_token" == "x" or "X-Acme-Key" == h:',
    'ACME_TOKEN == "x"',
    'if os.environ["ACME_TOKEN"] == h:',
    # An Identifier under an upper-case name outside any env or headers object.
    "ACME_ACCESS_KEY=" + _KEY_ID,
    # An empty key=; an unquoted name at a line end takes nothing from the next record.
    "GET /v1/x?key= HTTP/1.1",
    '{"url": "https://h/x?key=", "status": 200}',
    "ACME_TOKEN=",
    "retrying in 5s",
    "X-Acme-Key:",
    "Host: h",
    # An empty object.
    '{"mcpServers": {"fs": {"command": "npx", "env": {}, "args": ["-y"]}}}',
    # An object holding only an escaped line break, or only blanks to its line end.
    '{"text": "\\"env\\": {\\n}", "ts": 1}',
    '  "env": {  ',
)


#: The gateway.log stamp (``cli_logging``'s ``%H:%M:%S LEVEL name:``): each entry above is
#: one log record, so a value that may run past its line ends at the next entry.
_STAMP = "02:09:54 INFO seed: "


def test_bundle_redacts_values_under_custom_credential_names(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _isolate(monkeypatch, home)
    seeded = "\n".join(_STAMP + line for line, _ in _SEEDED)
    ordinary = "\n".join(_STAMP + line for line in _ORDINARY)
    # newline="": a seeded \r\n reaches the file as written on Windows too.
    (home / "gateway.log").write_text(seeded + "\n" + ordinary + "\n", newline="")

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")

    with zipfile.ZipFile(r.zip_path) as z:
        members = {name: z.read(name).decode() for name in z.namelist()}
    leaked = [v for _, values in _SEEDED for v in values for text in members.values() if v in text]
    assert leaked == []
    gateway = members["gateway.log"].splitlines()
    assert gateway[-len(_ORDINARY) :] == [_STAMP + line for line in _ORDINARY]
    assert _STAMP + "X-Custom-Auth: [REDACTED]" in gateway
    assert _STAMP + '{"pin_token":"[REDACTED]","page":2}' in gateway
    assert _STAMP + '{"passphrase": "[REDACTED]", "max_tokens": 4096}' in gateway
    # An object is replaced after its { to the end of its log record.
    assert _STAMP + '{"headers": {[REDACTED]' in gateway
    # A value under an unquoted name runs to its record end, here the end of the JSON
    # record's line.
    assert _STAMP + '{"text": "x\\nACME_TOKEN=[REDACTED]' in gateway
    # An object after a quoted name is not one item, so it runs to its record end, in the
    # name's quotes.
    assert _STAMP + '{"properties": {"x_token": "[REDACTED]"' in gateway
    # 166 seeded values, _LISTED's object, the WARN line's last word and the four header
    # values before a name whose value is on the next line, less one for each of the 12 rows
    # whose two share one replacement to their record end.
    assert r.redaction_summary["gateway.log"] == 160
    assert json.loads(members["manifest.json"])["total_redactions"] == r.total_redactions


def _scrubbed(text: str) -> str:
    """The bundle's credential scrub, without the home, host-name and login passes."""
    return diagnostics._scrub(text, bundle=True)[0]


#: A gateway.log record after the one under test, which no value may take.
_NEXT = "02:09:55 INFO kiro_crew.gateway: the next record stays\n"

#: The name styles a value is written after.
_STYLES = [
    lambda v: '"bot_token": %s' % v,
    lambda v: "'passphrase': %s" % v,
    lambda v: '"X-Acme-Key": %s' % v,
    lambda v: "X-Acme-Key: %s" % v,
    lambda v: "ACME_TOKEN = %s" % v,
    lambda v: "{'cfg': \"a\", 'api_secret': %s" % v,
    lambda v: '"bot_token": a b "api_token": %s' % v,
    lambda v: json.dumps({"text": '"bot_token": ' + v}),
]
_STYLE_IDS = [
    "member",
    "single-quoted-member",
    "header",
    "unquoted-header",
    "variable",
    "member-after-a-string",
    "member-in-a-line-value",
    "member-in-a-json-string",
]


@pytest.mark.parametrize("content", ["", "it's", 'say "hi"'], ids=["empty", "apostrophe", "quotes"])
@pytest.mark.parametrize(
    "opener",
    ["|", "|-", ">+", "|2-", "'''", '"""', "b'''", "x + '''", "# c", "&a", "!!str", ""],
    ids=[
        "literal",
        "literal-strip",
        "folded-keep",
        "literal-indent-strip",
        "triple-single",
        "triple-double",
        "bytes-triple-single",
        "expression-triple-single",
        "comment",
        "anchor",
        "tag",
        "empty-value",
    ],
)
@pytest.mark.parametrize("style", _STYLES, ids=_STYLE_IDS)
def test_bundle_redacts_a_value_that_is_not_one_clear_item_to_its_record_end(
    style, opener, content
):
    """A value that is not one clear item is replaced under any name to the end of its log
    record, and the next record stays."""
    blank = " # " if opener[:1] in ("|", ">") else " " if opener[:1] in ("#", "&", "!") else ""
    first = opener + blank + content if content else opener
    line = style(first + "\n  " + _V[5] + "\n  more")
    clean = _scrubbed("02:09:54 INFO x: " + line + "\n" + _NEXT)
    assert _V[5] not in clean
    assert clean.endswith("\n" + _NEXT)


@pytest.mark.parametrize(
    "shape",
    [
        "a,%s",
        "a;%s",
        "a)%s",
        "a]%s",
        "a}%s",
        "a\n  %s",
        "1,%s",
        "1;%s",
        "true)%s",
        "null]%s",
        "true\n  %s",
        "2024 \n\t%s",
        "null\n\n  %s",
        "true,\n  %s",
        "false\n%s",
        "123\r  %s",
        "true\n  (%s)",
        "true\n  [%s",
        "null\n  {%s",
        "true\n  ]%s",
        "true\n  12:00:00 %s",
        "42\n  2026-01-01 %s",
        "true\n  ],\n  %s",
    ],
    ids=[
        "comma",
        "semicolon",
        "parenthesis",
        "bracket",
        "brace",
        "continuation",
        "number-comma",
        "number-semicolon",
        "literal-parenthesis",
        "literal-bracket",
        "literal-continuation",
        "number-continuation",
        "literal-blank-line-continuation",
        "literal-comma-continuation",
        "literal-unindented-continuation",
        "number-carriage-return-continuation",
        "literal-parenthesis-led-continuation",
        "literal-bracket-led-continuation",
        "literal-brace-led-continuation",
        "literal-closing-bracket-led-continuation",
        "literal-time-led-continuation",
        "number-date-led-continuation",
        "literal-bracket-line-continuation",
    ],
)
@pytest.mark.parametrize("style", _STYLES, ids=_STYLE_IDS)
def test_bundle_redacts_a_bare_value_that_is_not_a_number_or_a_literal_to_its_record_end(
    style, shape
):
    """A bare value after a name that is not one number or literal, also one that a number
    or a literal starts or that a next line continues (a folded YAML scalar), even one a
    bracket, a time or a date leads, is replaced to the end of its log record, and the next
    record stays."""
    clean = _scrubbed("02:09:54 INFO x: " + style(shape % _V[5]) + "\n" + _NEXT)
    assert _V[5] not in clean
    assert clean.endswith("\n" + _NEXT)


@pytest.mark.parametrize(
    "blank", ["\u00a0", "\u3000", "\u2028"], ids=["no-break-space", "ideographic", "line-separator"]
)
def test_bundle_reads_a_line_a_unicode_blank_leads_as_a_continuation(blank):
    """A number or literal that a line led by any blank continues runs to its record end."""
    clean = _scrubbed('02:09:54 INFO x: "pin_token": true\n' + blank + _V[5] + "\n" + _NEXT)
    assert _V[5] not in clean
    assert clean.endswith("\n" + _NEXT)


def test_bundle_replaces_a_member_of_a_pretty_printed_object_alone():
    """A number or literal that a line led by a member or a bracket follows is one item,
    replaced alone."""
    raw = '{\n  "pin_token": %s,\n  "bot_token": null\n  },\n"x": 1\n' % _PIN
    assert _scrubbed(raw) == raw.replace(_PIN, '"[REDACTED]"').replace("null", '"[REDACTED]"')


@pytest.mark.parametrize(
    "shape",
    [
        'os.environ["ACME_API_KEY"] = "%s"',
        "process.env['ACME_TOKEN'] = '%s'",
        'headers["X-Acme-Key"] = "%s"',
        'os.environ[ "ACME_API_KEY" ] = "%s"',
        'os.environ["ACME_TOKEN"] += "%s"',
        '{"text": "os.environ[\\"ACME_TOKEN\\"]\\t= \\"%s\\""}',
    ],
    ids=[
        "environ-subscript",
        "env-subscript",
        "header-subscript",
        "spaced-subscript",
        "subscript-append",
        "subscript-escaped-tab",
    ],
)
def test_bundle_redacts_a_value_set_through_a_subscript(shape):
    """A quoted name may close a subscript before its separator."""
    clean = _scrubbed("02:09:54 INFO x: " + shape % _V[4] + "\n" + _NEXT)
    assert _V[4] not in clean
    assert clean.endswith("\n" + _NEXT)


#: An MCP server's headers and env as a Ruby hash writes them, with ``=>``.
_RUBY_HASHES = [
    ("string-keys", '{"headers"=>{"Api-Credential"=>"%s"}}'),
    ("spaced", '{"headers" => {"Api-Credential" => "%s"}}'),
    ("symbol-key", '{:headers => {"Api-Credential" => "%s"}}'),
    ("suffix-headers", '{http_headers=>{"Api-Credential"=>"%s"}}'),
    ("env", '{"env"=>{"ACME_PIN"=>"%s"}}'),
]
#: A text as written, and one and two JSON strings deep.
_DEPTHS = [("raw", str), ("json", json.dumps), ("json-twice", lambda t: json.dumps(json.dumps(t)))]


@pytest.mark.parametrize(
    ("shape", "depth"),
    [(shape, depth) for _, shape in _RUBY_HASHES for _, depth in _DEPTHS],
    ids=[f"{name}-{deep}" for name, _ in _RUBY_HASHES for deep, _ in _DEPTHS],
)
def test_bundle_redacts_an_object_a_ruby_hash_sets(shape, depth):
    """An object a Ruby hash sets with ``=>``, raw or in escaped quotes, is replaced after its
    ``{`` to its record end, so a header with no credential word in it goes too."""
    text = depth(shape % synth(20, seed=180))
    opened = text[: text.index("{", text.index("=>")) + 1]
    assert _scrubbed("02:09:54 INFO x: " + text + "\n" + _NEXT) == (
        "02:09:54 INFO x: " + opened + "[REDACTED]\n" + _NEXT
    )


#: Each spelling of the one separator every rule reads.
_SPELLINGS = [
    ("arrow", "=>"),
    ("spaced-arrow", " => "),
    ("colon", ":"),
    ("equals", "="),
    ("colon-equals", ":="),
    ("double-colon-equals", "::="),
    ("question-equals", "?="),
    ("plus-equals", "+="),
]
#: One shape per rule: ``{s}`` is the separator, ``%s`` the value.
_RULE_SHAPES = [
    ("quoted-header", '"X-Acme-Key"{s}"%s"'),
    ("unquoted-header", "X-Acme-Key{s}%s"),
    # A quoted name that another reading takes whole does not hide the header line in it.
    ("header-in-a-quoted-name", '"X-Acme-Key: %s a_token"{s}1'),
    ("upper-case", "ACME_CLIENT_KEY{s}%s"),
    ("member", '"bot_token"{s}"%s"'),
    # The whole reading takes 'a ... b_token' as one name, so only the inner one reads this.
    ("inner-member", '{{\'a "bot_token"{s}"%s" b_token\'{s}1}}'),
    ("env-object", '{{"env"{s}{{"A"{s}"%s"}}}}'),
    ("headers-object", '{{"headers"{s}{{"Api-Credential"{s}"%s"}}}}'),
    ("suffix-headers-object", '{{http_headers{s}{{"Api-Credential"{s}"%s"}}}}'),
    ("key", "GET /x?key{s}%s&alt=json"),
]
_RULE_SEPARATORS = [
    (f"{rule}-{name}", shape.format(s=s))
    for rule, shape in _RULE_SHAPES
    for name, s in _SPELLINGS
    if rule != "key" or " " not in s  # a URL holds no blank
]


@pytest.mark.parametrize(
    "shape", [shape for _, shape in _RULE_SEPARATORS], ids=[i for i, _ in _RULE_SEPARATORS]
)
def test_bundle_every_rule_reads_every_separator(shape):
    """Every rule reads the same separator after its name, so no spelling of it that one
    rule reads lets a value past another."""
    value = synth(20, seed=181)
    clean = _scrubbed("02:09:54 INFO x: " + shape % value + "\n" + _NEXT)
    assert value not in clean
    assert clean.endswith("\n" + _NEXT)


_RUN_ON = "x: ACME_TOKEN = (\n  '%s',\n  'b')\nend\n" % _V[2]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # A value that runs on takes the rest of the text.
        (_RUN_ON, "x: ACME_TOKEN = [REDACTED]\n"),
        # A subscript before a colon is a condition, not an assignment.
        (
            'if os.environ["ACME_TOKEN"]:\n    connect()\n',
            'if os.environ["ACME_TOKEN"]:\n    connect()\n',
        ),
    ],
    ids=["run-on", "subscript-condition"],
)
def test_bundle_text_with_no_record_start_is_one_record(raw, expected):
    """versions.txt, the user's note or one crash report has no line that starts a record."""
    assert _scrubbed(raw) == expected


@pytest.mark.parametrize(
    "start",
    [
        "02:09:55 WARNING kiro_crew.x: next",
        "2026-12-21 10:00:00,123 INFO next",
        "\x1b[2m2026-12-21T10:00:00.123Z\x1b[0m \x1b[32m INFO\x1b[0m next",
        "[INFO] session started",
        '{"timestamp": "2026-12-21T10:00:00Z", "event": "next"}',
        "=" * 72,
    ],
    ids=["gateway-time", "date", "kiro-cli-colour", "level-tag", "kiro-cli-json-event", "crash"],
)
def test_bundle_run_on_ends_where_the_next_record_starts(start):
    """A gateway.log time, a date, a kiro-cli line led by colour codes (the scrub strips
    their ESC), a kiro-chat.log ``[LEVEL]`` tag, a kiro-cli JSON event or the line of 72
    ``=`` that opens a crash.log report starts a record."""
    clean = _scrubbed(_RUN_ON + start + "\nafter\n")
    assert clean == "x: ACME_TOKEN = [REDACTED]\n" + start.replace("\x1b", "") + "\nafter\n"


@pytest.mark.parametrize(
    "start",
    [
        "02:09:55 INFO kiro_crew.gateway: next",
        "\x1b[2m2026-12-21T10:00:00.123Z\x1b[0m \x1b[32m INFO\x1b[0m next",
        "[INFO] next",
        '{"timestamp": "2026-12-21T10:00:00Z", "event": "next"}',
        "=" * 72,
        None,
    ],
    ids=["gateway-time", "kiro-cli-colour", "level-tag", "kiro-cli-json-event", "crash", "none"],
)
def test_bundle_cut_log_starts_at_its_first_record_start(tmp_path, monkeypatch, start):
    """A cut that drops a record's name line drops that record's later lines too, up to the
    next record start; with none left, only the cut notice stays. An uncut log is not trimmed."""
    home = tmp_path / "home"
    _isolate(monkeypatch, home)
    secret = synth(20, seed=170)
    rest = ("" if start is None else start + "\n") + "after\n"
    tail = "  %s\n" % secret + rest
    # The window starts five bytes before the end of the line that names the value.
    monkeypatch.setattr(diagnostics, "_MAX_MEMBER_BYTES", len(tail) + 5)
    monkeypatch.setattr(diagnostics, "_LEAD_IN_BYTES", 0)
    named = '02:09:53 INFO x: "passphrase": |\n'
    (home / "gateway.log").write_text("x" * 50 + "\n" + named + tail, newline="")
    uncut = "  continued\n" + rest
    (home / "gateway.log.prev").write_text(uncut, newline="")

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")

    with zipfile.ZipFile(r.zip_path) as z:
        cut, prev = (z.read(name).decode() for name in ("gateway.log", "gateway.log.prev"))
    note = "...[truncated: showing last %d bytes]...\n" % (len(tail) + 5)
    assert cut == note + ("" if start is None else rest.replace("\x1b", ""))
    assert prev == diagnostics._scrub_bundle(uncut)[0]


@pytest.mark.parametrize(
    ("before", "window"),
    [
        ('02:09:53 INFO x: "bot_tok', 'en":\n02:09:54 INFO %s\n'),
        ('02:09:53 INFO x: "bot_token":\n', "02:09:54 INFO %s\n"),
        ("02:09:53 INFO x", 'yz\n  "bot_token":\n02:09:54 INFO %s\n'),
        ('02:09:53 INFO x: "a_tok', 'en":\n02:09:54 INFO %s "b_token":\n02:09:54 INFO %s\n'),
        ('02:09:53 INFO x: "bot_token": \\t', "\n02:09:54 INFO %s\n"),
        ('02:09:53 INFO x: "bot_token" =>', " \n02:09:54 INFO %s\n"),
        ('02:09:53 INFO x: "bot_tok', 'en":\u200b\n02:09:54 INFO %s\n'),
        ('02:09:53 INFO x: "bot_tok', 'en":\n\u200b\n02:09:54 INFO %s\n'),
        ("02:09:53 INFO x", 'yz\n  "bot_token": \u200b\n02:09:54 INFO %s\n'),
        ('02:09:53 INFO x: "bot_token" =', "\u200b>\n02:09:54 INFO %s\n"),
    ],
    ids=[
        "separator",
        "line-start",
        "name-on-a-dropped-line",
        "chain",
        "split-escape",
        "split-arrow",
        "hidden-after-separator",
        "hidden-blank-line",
        "hidden-after-a-dropped-separator",
        "hidden-inside-an-arrow",
    ],
)
def test_bundle_cut_log_drops_a_record_a_dropped_line_may_open(
    tmp_path, monkeypatch, before, window
):
    """The line a cut falls in, or a line the trim drops after it, that ends with a separator
    or holds only blanks may open a value on the next record, so that record goes too; so
    may a cut line that holds only what the cut split of an escaped blank or a ``=>``. Each
    line is read as the scrub reads it, so a hidden character in it changes nothing."""
    home = tmp_path / "home"
    _isolate(monkeypatch, home)
    window = window.replace("%s", synth(20, seed=173)) + _NEXT
    # The window is the text after *before*, in bytes.
    size = len(window.encode())
    monkeypatch.setattr(diagnostics, "_MAX_MEMBER_BYTES", size)
    monkeypatch.setattr(diagnostics, "_LEAD_IN_BYTES", 0)
    log = "x" * 50 + "\n" + before + window
    (home / "gateway.log").write_text(log, encoding="utf-8", newline="")

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")

    with zipfile.ZipFile(r.zip_path) as z:
        cut = z.read("gateway.log").decode()
    assert cut == "...[truncated: showing last %d bytes]...\n" % size + _NEXT


def test_tail_truncation_keeps_credentials_attached_to_their_anchor(tmp_path, monkeypatch):
    """A byte-offset tail must not strip a header name off its own credential.

    ``_EXTRA_REDACTIONS`` anchors on the header NAME and redacts to end-of-line,
    so a cut landing *inside* `Authorization: Basic <b64>` would keep the secret
    and drop the token that redacts it. The tail therefore starts on a line
    boundary. Built with a tiny max_bytes so the boundary is exercised without
    writing 4 MiB. Its lines start records, as a cut member starts at one.
    """
    home = tmp_path / "home"
    _isolate(monkeypatch, home)
    monkeypatch.setattr(diagnostics, "_MAX_MEMBER_BYTES", 200)
    monkeypatch.setattr(diagnostics, "_LEAD_IN_BYTES", 0)

    secret = "TAILboundaryLEAK123456789abcdefXYZ"
    # Pad so the 200-byte window starts partway through the padding line.
    log = "x" * 300 + f"\n02:09:54 Authorization: Basic {secret}\n02:09:55 tail marker line\n"
    (home / "gateway.log").write_text(log)

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")
    with zipfile.ZipFile(r.zip_path) as z:
        gw = z.read("gateway.log").decode()

    assert "tail marker line" in gw, "tail did not include the end of the log"
    assert secret not in gw, "credential survived: tail cut it off its redaction anchor"


def _cut_member(window: str, monkeypatch: pytest.MonkeyPatch, lead_in: int) -> str:
    """What the bundle keeps of a cut log whose last bytes, lead-in included, are *window*."""
    monkeypatch.setattr(diagnostics, "_LEAD_IN_BYTES", lead_in)
    note = "...[truncated: showing last %d bytes]...\n"
    read = diagnostics._MAX_MEMBER_BYTES + lead_in
    clean = diagnostics._scrub_member(note % read + window)[0]
    assert clean.startswith(note % diagnostics._MAX_MEMBER_BYTES)
    return clean.partition("\n")[2]


def _left_of(body: list[str], clean: str) -> list[str]:
    """The lines of *body* any 12 characters of which are in *clean*."""
    return [b for b in body if any(b[k : k + 12] in clean for k in range(0, 52, 4))]


_KEY_KINDS = ("PRIVATE KEY", "RSA PRIVATE KEY", "PGP PRIVATE KEY BLOCK")
_FILLER = "02:09:4%d INFO x: an ordinary line of the log\n"


@pytest.mark.parametrize("stamped", [True, False], ids=["stamped", "plain"])
@pytest.mark.parametrize("kind", _KEY_KINDS)
def test_bundle_cut_log_keeps_no_part_of_a_private_key_or_of_the_value_around_it(
    kind, stamped, monkeypatch
):
    """A named value over many lines holds a private key. Wherever the read starts, and so
    wherever the kept text starts, before, on, in or after them, no part of either stays."""
    chars = string.ascii_letters + string.digits + "+/"
    body = [synth(64, chars, seed=200 + i) for i in range(6)]
    block = ["-----BEGIN %s-----" % kind, *body[:5], "-----END %s-----" % kind]
    stamp = "02:09:50 INFO x: " if stamped else ""
    # A key with a stamp on each line ends the value; without, the value goes on after it.
    after = [] if stamped else ["  " + body[5]]
    secret = '02:09:50 INFO x: "passphrase": |\n' + "".join(stamp + li + "\n" for li in block)
    secret += "".join(li + "\n" for li in after)
    before = "".join(_FILLER % (i % 10) for i in range(len(secret) // len(_FILLER) + 2))
    log = before + secret + _NEXT * 30
    for start in range(0, len(before + secret), 5):
        clean = _cut_member(log[start:], monkeypatch, lead_in=len(secret))
        assert not _left_of(body, clean), (start, clean)
        assert clean.endswith(_NEXT), (start, clean)


@pytest.mark.parametrize("ends", list(itertools.product((True, False), repeat=2)))
@pytest.mark.parametrize(
    "kinds", [*((k, k) for k in _KEY_KINDS), *itertools.permutations(_KEY_KINDS, 2)]
)
def test_bundle_cut_log_with_two_keys_in_every_order_keeps_no_more_than_the_whole_log(
    kinds, ends, monkeypatch
):
    """Two keys logged into each other line by line, in every order, the read started at
    every line: no key line stays that the scrub of the same log without a cut replaces."""
    names = [[hashlib.sha256(b"%d-%d" % (k, i)).hexdigest() for i in range(2)] for k in range(2)]
    body = names[0] + names[1]
    keys = [
        ["-----BEGIN %s-----" % kind, *lines] + ["-----END %s-----" % kind] * end
        for kind, lines, end in zip(kinds, names, ends)
    ]
    total = len(keys[0]) + len(keys[1])
    for first in itertools.combinations(range(total), len(keys[0])):
        turns = [iter(keys[0]), iter(keys[1])]
        secret = ["02:09:51 INFO x: %s\n" % next(turns[at not in first]) for at in range(total)]
        lead_in = len("".join(secret))
        before = [_FILLER % 1] * (lead_in // len(_FILLER) + 2)
        log = before + secret + [_NEXT] * 20
        whole = _left_of(body, diagnostics._scrub_bundle("".join(log))[0])
        for start in range(0, len(before) + total, 2):
            window = "x\n" + "".join(log[start:])
            left = _left_of(body, _cut_member(window, monkeypatch, lead_in))
            assert not set(left) - set(whole), (first, start)


def test_bundle_cut_log_never_keeps_a_line_of_its_lead_in(monkeypatch):
    """A lead-in the scrub lengthens, by a tag in place of each short value, is still left
    out whole: what follows the cut key at its start does not move the kept text back. One
    the scrub shortens costs as many lines after it as the scrub joined."""
    body = [hashlib.sha256(b"%d" % i).hexdigest() for i in range(40)]
    end = "02:09:50 INFO x: -----END %s-----\n" % _KEY_KINDS[0]
    begin = end.replace("END", "BEGIN")
    key_lines = ["02:09:50 INFO x: %s\n" % li for li in body]
    short_value = "02:09:51 INFO x: ACME_TOKEN=ab\n"
    lines = ["02:09:52 INFO x: line %03d\n" % i for i in range(100)]
    # The cut took the BEGIN line; the key's lines go on to the lead-in's very end.
    lead_in = "x\n" + "".join(short_value * 5 + li for li in key_lines) + end
    assert len(diagnostics._scrub_bundle(lead_in)[0]) > len(lead_in) + 1000
    # The line right after the lead-in is judged as a cut line, and goes.
    clean = _cut_member(lead_in + "".join(lines), monkeypatch, len(lead_in))
    assert clean == "".join(lines[1:])

    lead_in = "x\n" + begin + "".join(key_lines) + end
    assert len(diagnostics._scrub_bundle(lead_in)[0]) < len(lead_in) - 1000
    clean = _cut_member(lead_in + "".join(lines), monkeypatch, len(lead_in))
    joined = len(key_lines)
    assert clean == "".join(lines[joined + 1 :])


def test_bundle_cut_log_with_a_begin_line_at_the_end_of_a_line_longer_than_the_lead_in(
    monkeypatch,
):
    body = [hashlib.sha256(b"%d" % i).hexdigest() for i in range(5)]
    begin = "-----BEGIN %s-----\n" % _KEY_KINDS[0]
    key = "".join("02:09:50 INFO x: %s\n" % li for li in body) + begin.replace("BEGIN", "END")
    clean = _cut_member("field " * 200 + begin + key + _NEXT * 9, monkeypatch, lead_in=600)
    assert not _left_of(body, clean) and clean.endswith(_NEXT)


def test_bundle_scrub_never_adds_a_line_break():
    """The lead-in is counted in lines, so no pass may put a line break into the text: not
    the strip of hidden characters, not a tag a rule writes, not a rule on what it matches."""
    from kiro_crew import diagnostics_bundle_names
    from kiro_crew.security.redaction import CREDENTIAL_REDACTION_TAGS
    from kiro_crew.validation import strip_hidden_unicode

    every_character = "".join(map(chr, range(0x110000)))
    assert strip_hidden_unicode(every_character).count("\n") == 1
    tags = [*CREDENTIAL_REDACTION_TAGS, diagnostics_bundle_names._REPLACEMENT]
    tags += [replacement for _, replacement in diagnostics._EXTRA_REDACTIONS]
    assert not [tag for tag in tags if "\n" in tag]
    body = "".join(li + "\n" for li in _V[:5])
    keys = ["-----BEGIN %s-----\n%s-----END %s-----\n" % (k, body, k) for k in _KEY_KINDS]
    for text in [*(line for line, _ in _SEEDED), *_ORDINARY, _RUN_ON, *keys]:
        assert diagnostics._scrub_bundle(text)[0].count("\n") <= text.count("\n"), text


def test_bundle_cut_log_keeps_only_the_notice_when_no_record_starts_after_the_lead_in(monkeypatch):
    window = "x\n02:09:51 INFO x: " + "field " * 100 + "\n"
    assert _cut_member(window, monkeypatch, lead_in=300) == ""
    assert _cut_member(window.removesuffix("\n"), monkeypatch, lead_in=300) == ""
    assert _cut_member("field " * 200, monkeypatch, lead_in=300) == ""
    # An unterminated key is replaced to the end of the text, every line of it joined.
    begin = "02:09:51 INFO x: -----BEGIN %s-----\n" % _KEY_KINDS[0]
    key = begin + "".join("02:09:51 INFO x: %s\n" % v for v in _V[:20])
    assert _cut_member("x\n" + key, monkeypatch, lead_in=300) == ""
    assert _cut_member(window + _NEXT, monkeypatch, lead_in=300) == _NEXT


def test_bundle_keeps_a_log_that_was_cut_when_it_was_copied(tmp_path, monkeypatch):
    """A kept copy of an exited runtime's log starts with the note of its own cut. The bundle
    reads it whole, so it has no lead-in: its lines stay, with that note."""
    home = tmp_path / "home"
    _isolate(monkeypatch, home)
    monkeypatch.setattr(diagnostics, "_LEAD_IN_BYTES", 400)
    monkeypatch.setattr(diagnostics, "_MAX_MEMBER_BYTES", 1600)
    note = "...[truncated: showing last 400 bytes]...\n"
    kept = "".join(_FILLER % (i % 10) for i in range(8))
    (home / "gateway.log").write_text(note + "of a line\n" + kept, newline="")

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")

    with zipfile.ZipFile(r.zip_path) as z:
        assert z.read("gateway.log").decode() == note + kept


def test_bundle_reads_a_lead_in_and_leaves_it_out_only_when_the_log_is_cut(tmp_path, monkeypatch):
    """The bundle ships a log that the kept size and the lead-in hold whole, with no notice.
    One line more, and it is cut: the lead-in is scrubbed with the rest, then left out."""
    home = tmp_path / "home"
    _isolate(monkeypatch, home)
    secret = synth(20, seed=171)
    log = _FILLER % 1 + '02:09:52 INFO x: "passphrase": |\n  %s\n  %s\n' % (secret, secret)
    named = len(_FILLER % 1) + len('02:09:52 INFO x: "passphrase": |\n')
    log += _NEXT * 3
    monkeypatch.setattr(diagnostics, "_LEAD_IN_BYTES", named)
    monkeypatch.setattr(diagnostics, "_MAX_MEMBER_BYTES", len(log) - named)
    (home / "gateway.log").write_text(_FILLER % 0 + log, newline="")
    (home / "gateway.log.prev").write_text(log, newline="")

    r = diagnostics.collect_bundle(output_dir=tmp_path / "out")

    with zipfile.ZipFile(r.zip_path) as z:
        cut, whole = (z.read(name).decode() for name in ("gateway.log", "gateway.log.prev"))
    assert whole == diagnostics._scrub_bundle(log)[0]
    assert secret not in cut + whole and "[REDACTED]" in whole
    note = "...[truncated: showing last %d bytes]...\n" % (len(log) - named)
    assert cut.startswith(note) and cut.endswith(_NEXT)
    assert _FILLER % 0 not in cut


@pytest.mark.parametrize("sep", [s for _, s in _SPELLINGS], ids=[name for name, _ in _SPELLINGS])
def test_bundle_a_line_that_ends_with_a_separator_may_open_a_value(sep):
    """A line that ends with any separator, or with one and blanks, may open a value on the
    next line; one that ends with a ``>`` alone does not."""
    from kiro_crew import diagnostics_bundle_names

    assert diagnostics_bundle_names.opens_value('"bot_token"' + sep)
    assert diagnostics_bundle_names.opens_value('"bot_token"' + sep + "  ")
    assert not diagnostics_bundle_names.opens_value("x >")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            '"env": {"AWS_ACCESS_KEY_ID": "%s", "ROLE": "%s", "ACME_PIN": "%s"}'
            % (_KEY_ID, _ARN, synth(20, seed=171)),
            '"env": {[REDACTED]%s[REDACTED]%s[REDACTED]' % (_KEY_ID, _ARN),
        ),
        (
            "{'env': {'K': '%s'}, 'bot_token': x y}" % _KEY_ID,
            "{'env': {[REDACTED]%s[REDACTED]" % _KEY_ID,
        ),
        # Not the whole of a quoted string: a data URI's payload, a word of a passphrase.
        (
            '"env": {"CERT": "data:application/octet-stream;base64,%s"}' % synth(32, seed=172),
            '"env": {[REDACTED]',
        ),
        ('"passphrase": "a %s b"' % _KEY_ID, '"passphrase": "[REDACTED]"'),
        ('"passphrase": a "%s" b' % _KEY_ID, '"passphrase": [REDACTED]%s[REDACTED]' % _KEY_ID),
        # Quotes at two escape depths bound no one string.
        ('"env": {"P": "%s\\"%s"}' % (_KEY_ID, _V[6]), '"env": {[REDACTED]'),
        ('"env": {"P": "%s\\"%s"}' % (_V[6], _KEY_ID), '"env": {[REDACTED]'),
    ],
    ids=[
        "env-object",
        "python-repr",
        "data-uri",
        "word-of-a-string",
        "run-on",
        "escaped-quote-after",
        "escaped-quote-before",
    ],
)
def test_bundle_keeps_an_identifier_that_is_a_whole_quoted_string(raw, expected):
    """A value replaced past one item keeps an Identifier the shared redaction never
    redacts, such as an AWS access key ID or an ARN, when it is the whole of a quoted
    string; the rest of the value goes."""
    assert _scrubbed("02:09:54 INFO x: " + raw + "\n" + _NEXT) == (
        "02:09:54 INFO x: " + expected + "\n" + _NEXT
    )


#: Its first letter is not n, r or t, so a backslash before it escapes no line break or tab.
_ENDS = synth(20, seed=177)
#: A value that the separator rows below set.
_SET = synth(20, seed=182)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # A run of separators that a word or a bare backslash follows ends nothing.
        ('"passphrase": true, %s more' % _ENDS, '"passphrase": "[REDACTED]"'),
        ("'passphrase': null; %s" % _ENDS, "'passphrase': '[REDACTED]'"),
        ('"passphrase": 1234) %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": true} %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": false], %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": 12, %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": true, \\%s' % _ENDS, '"passphrase": "[REDACTED]"'),
        # Nor does a { or [ that a word follows, after a bare item or a string.
        ('"passphrase": true,{horse battery %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": true, [horse battery %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": true; {horse %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ("'passphrase': null;[%s" % _ENDS, "'passphrase': '[REDACTED]'"),
        ('"passphrase": true],[%s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": 123, [horse %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": "abc",{%s' % _ENDS, '"passphrase": "[REDACTED]"'),
        # Nor does an empty pair that a word follows.
        ('"passphrase": true,[] horse %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": true, {} %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": true,[[]] %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        # A next line a backslash leads continues the item unless it escapes a quote.
        ('"passphrase": true\n  \\%s' % _ENDS, '"passphrase": "[REDACTED]"'),
        # So does an indented next line after a run that ends with an opening bracket.
        ('"passphrase": true, {\n  %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": true, [\n  horse %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        # A key= value is replaced whatever it holds: an apostrophe, escaped or not, a
        # closing one included, a literal or a number.
        ("GET /v1/x?key='%s HTTP/1.1" % _ENDS, "GET /v1/x?key=[REDACTED] HTTP/1.1"),
        ("GET /v1/x?key=ab'%s HTTP/1.1" % _ENDS, "GET /v1/x?key=[REDACTED] HTTP/1.1"),
        (
            '{"url": "https://h.example/x?key=ab\'%s"}' % _ENDS,
            '{"url": "https://h.example/x?key=[REDACTED]"}',
        ),
        ("GET /v1/x?key=ab\\'%s HTTP/1.1" % _ENDS, "GET /v1/x?key=[REDACTED] HTTP/1.1"),
        (
            "('https://h.example/x?key=ab\\'%s&q=\"x\"', 'y')" % _ENDS,
            "('https://h.example/x?key=[REDACTED]\"x\"', 'y')",
        ),
        (
            "curl 'https://h.example/x?key=ab'\\''%s'" % _ENDS,
            "curl 'https://h.example/x?key=[REDACTED]",
        ),
        ("GET /v1/x?key=',%s HTTP/1.1" % _ENDS, "GET /v1/x?key=[REDACTED] HTTP/1.1"),
        (
            "{'url': 'https://h.example/x?key=%s'}" % _ENDS,
            "{'url': 'https://h.example/x?key=[REDACTED]",
        ),
        (
            "('https://h.example/x?key=%s', 'y')" % _ENDS,
            "('https://h.example/x?key=[REDACTED] 'y')",
        ),
        (
            "{'url': 'https://h.example/x?key=%s\\\\'}" % _ENDS,
            "{'url': 'https://h.example/x?key=[REDACTED]",
        ),
        ("GET /v1/x?key=None HTTP/1.1", "GET /v1/x?key=[REDACTED] HTTP/1.1"),
        # After key a bare = sets, whatever follows it.
        ("GET /x?key=='%s'&alt=json" % _SET, "GET /x?key=[REDACTED]"),
        ("GET /x?key===%s&alt=json" % _SET, "GET /x?key=[REDACTED]"),
        # A raw header value is replaced, a literal too.
        ("X-Acme-Key: None", "X-Acme-Key: [REDACTED]"),
        ("GET /v1/x?key=12345 HTTP/1.1", "GET /v1/x?key=[REDACTED] HTTP/1.1"),
        # An HTTP field name may hold an apostrophe.
        ("X-O'Brien-Key: %s" % _ENDS, "X-O'Brien-Key: [REDACTED]"),
        # A line that parses as JSON from its first { or [ ends a member's item; on any other
        # line a quote after the item's comma does not end it.
        ('[{"bot_token": null}, {"b": 1}]', '[{"bot_token": "[REDACTED]"}, {"b": 1}]'),
        ('[{"a_token": true},{"b": 1}]', '[{"a_token": "[REDACTED]"},{"b": 1}]'),
        ('[[{"a_token": true}], [{"b": 1}]]', '[[{"a_token": "[REDACTED]"}], [{"b": 1}]]'),
        ('{"bot_token": "%s", "page": 2}' % _ENDS, '{"bot_token": "[REDACTED]", "page": 2}'),
        ('[INFO] {"a_token": true, "b": 1}', '[INFO] {"a_token": "[REDACTED]", "b": 1}'),
        ('"passphrase": true, "two words %s"' % _ENDS, '"passphrase": "[REDACTED]"'),
        # A quote-led next line that does not start a member continues the item.
        ('"passphrase": true\n  "two words %s"' % _ENDS, '"passphrase": "[REDACTED]"'),
        ('"passphrase": true\n  correct horse %s' % _ENDS, '"passphrase": "[REDACTED]"'),
        # Only a : starts a member there, so a quoted name that = or => sets continues it.
        ('"bot_token": 4096\n  "region" => %s' % _SET, '"bot_token": "[REDACTED]"'),
        ('"bot_token": 4096\n  "region" = %s' % _SET, '"bot_token": "[REDACTED]"'),
        # So does one a raw quoted name leads whose colon an escape, not a blank, follows.
        ('"passphrase": true\n  "a":\\t%s' % _ENDS, '"passphrase": "[REDACTED]"'),
        # The next record, or a next line that starts a member past its opening brackets,
        # ends the item.
        ('"passphrase": true', '"passphrase": "[REDACTED]"'),
        ('"passphrase": true,', '"passphrase": "[REDACTED]",'),
        ("[{'bot_token': None},\n {'page': 2}]", "[{'bot_token': '[REDACTED]'},\n {'page': 2}]"),
        (
            json.dumps({"t": '{\n  "bot_token": null,\n  "page": 2\n}'}),
            json.dumps({"t": '{\n  "bot_token": "[REDACTED]",\n  "page": 2\n}'}),
        ),
        ("{'bot_token': '%s', 'page': 2}" % _ENDS, "{'bot_token': '[REDACTED]'"),
        ('{"a_token": null}, {}', '{"a_token": "[REDACTED]"'),
        ('{"a_token": null}, {\n  "b": 1}', '{"a_token": "[REDACTED]"'),
        (
            '{"t": "[{\\"a_token\\": true}, {\\"b\\": 1}]"}',
            '{"t": "[{\\"a_token\\": \\"[REDACTED]\\"',
        ),
        (
            '{"t": "\\"bot_token\\": 12345, \\"page\\": 2"}',
            '{"t": "\\"bot_token\\": \\"[REDACTED]\\"',
        ),
        # A name on a JSON line whose value is on the next line is not a member there.
        ('["passphrase"]\n  = true two words %s' % _ENDS, '["passphrase"]\n  = "[REDACTED]"'),
    ],
    ids=[
        "comma-then-words",
        "semicolon-then-word",
        "number-parenthesis",
        "brace",
        "bracket-comma",
        "number-comma",
        "comma-then-backslash",
        "comma-brace-then-words",
        "comma-bracket-then-words",
        "semicolon-brace-then-word",
        "semicolon-bracket-then-word",
        "bracket-comma-bracket-then-word",
        "number-comma-bracket-then-word",
        "string-comma-brace-then-word",
        "comma-empty-list-then-words",
        "comma-empty-object-then-word",
        "comma-nested-empty-lists-then-word",
        "backslash-led-line",
        "brace-then-indented-line",
        "bracket-then-indented-line",
        "key-apostrophe-first",
        "key-apostrophe-inside",
        "key-apostrophe-in-a-json-string",
        "key-escaped-apostrophe",
        "key-escaped-apostrophe-in-a-python-repr",
        "key-shell-quoted-apostrophe",
        "key-apostrophe-comma",
        "key-in-a-python-dict",
        "key-in-a-python-tuple",
        "key-backslashes-before-a-closing-apostrophe",
        "key-literal",
        "key-double-equals-before-a-quote",
        "key-triple-equals",
        "header-literal",
        "key-number",
        "header-apostrophe",
        "list-of-objects",
        "list-of-objects-no-blank",
        "list-of-lists-of-objects",
        "json-member",
        "json-after-a-level-tag",
        "literal-comma-quote",
        "literal-quoted-continuation",
        "literal-folded-words",
        "number-arrow-set-name-continuation",
        "number-equals-set-name-continuation",
        "literal-escaped-tab-after-a-raw-member-colon",
        "literal-before-the-next-record",
        "literal-comma",
        "pprint-list-of-objects",
        "escaped-pretty-printed-object",
        "python-member",
        "object-then-empty-object",
        "object-then-pretty-printed-object",
        "escaped-list-of-objects",
        "escaped-member",
        "json-name-then-a-value-on-the-next-line",
    ],
)
def test_bundle_ends_a_value_only_where_the_value_ends(raw, expected):
    """A value's first item is the whole value only when blanks, commas and closing brackets
    alone follow it to its line end and then, past any lines of brackets and commas alone,
    the text ends, the next record starts, or the next line starts a member past its opening
    brackets; or when its line parses as JSON. Such an item is replaced alone, a bare number
    or literal too, and after a bare one only blanks (also escaped ones such as ``\\t``),
    commas, closing brackets, line breaks (raw or escaped) and bracket-only lines stay. A
    raw header value is replaced, a literal too, a ``key=`` value whatever it holds, and an
    HTTP field name may hold an apostrophe. Any other value goes to its record end."""
    assert _scrubbed("02:09:54 INFO x: " + raw + "\n" + _NEXT) == (
        "02:09:54 INFO x: " + expected + "\n" + _NEXT
    )


@pytest.mark.parametrize(
    ("build_pump", "expect"),
    [
        (lambda n: "X-Acme-Key" + " " * n + "!", _unchanged),
        (lambda n: "x-" * n, _unchanged),
        # A run of name characters is read once, from its start: tchars holding many X-, a
        # word before _headers.
        (lambda n: "x-." * n, _unchanged),
        (lambda n: ".x-key" * n, _unchanged),
        (lambda n: "a_" * n + "x: {", _unchanged),
        (lambda n: "ACME_CLIENT_KEY" + "\t" * n + "!", _unchanged),
        (lambda n: "A" + "_A" * n, _unchanged),
        (lambda n: "A_KEY " * n, _unchanged),
        (lambda n: '"bot_token"' + " " * n + "!", _unchanged),
        (
            lambda n: '"bot_token":' + "\\n " * n + "!",
            lambda text: (text[:-1] + '"[REDACTED]"', 1),
        ),
        (lambda n: "?key" + " " * n + "!", _unchanged),
        (lambda n: "_" * n + "A_KEY", _unchanged),
        (lambda n: "ACME_CLIENT_KEY" + "\\t" * n + "!", _unchanged),
        # An object's span: one walk to its record end, whatever the members hold.
        (lambda n: '"env": {' + ": " * n, _open_env),
        (lambda n: '"env": {' + "'\"'" * n, _open_env),
        (lambda n: '"env": {"' + '\\"' * n, _open_env),
        (lambda n: '"env": {' + '"x"y' * n, _open_env),
        (lambda n: '"env": {' + '"a": "b", ' * n, _open_env),
        (lambda n: '"env": {' + '"a": "b", ' * n + "}", _open_env),
        (lambda n: '"env": {' + "\\t\\n " * n + "\r", _unchanged),
        # A triple-quoted value, left open, closed on a later line or holding escaped
        # quotes, runs to its record end; line breaks before a separator.
        (lambda n: '"a_token": """' + "x " * n, lambda text: ('"a_token": "[REDACTED]" ', 1)),
        (
            lambda n: '"a_token": """' + "x\n" * n + '"""',
            lambda text: ('"a_token": "[REDACTED]"', 1),
        ),
        (
            lambda n: '"passphrase" = """' + '\\"""' * n,
            lambda text: ('"passphrase" = "[REDACTED]"', 1),
        ),
        (lambda n: '"bot_token"' + "\n " * n + "!", _unchanged),
        # The rest of a line after a name: strings before it, strings and escaped newlines
        # in it, apostrophes before it, and a rest that opens with a string and runs on.
        (lambda n: '"a", ' * n + '"x A_KEY=b"', _last_value),
        (lambda n: '"' + '\\"a\\", ' * n + 'A_KEY=b"', _last_value),
        (
            lambda n: '{"t": "A_KEY=' + "a\\\\n" * n + '"}',
            lambda text: ('{"t": "A_KEY=[REDACTED]', 1),
        ),
        (lambda n: "A_KEY=" + '"a \\"b\\"" ' * n + "c", lambda text: ("A_KEY=[REDACTED]", 1)),
        (lambda n: "don't " * n + "A_KEY=b", lambda text: (text[:-1] + "[REDACTED]", 1)),
        (lambda n: "sh 'A_KEY=" + "'\\''b" * n + "'", lambda text: ("sh 'A_KEY=[REDACTED]", 1)),
        # A quoted name is read to its closing quote: one with none, one with no separator,
        # the other quote inside one, the other quote and a separator inside one, and a
        # header's with none.
        (lambda n: '"' + "a_token " * n, _unchanged),
        (lambda n: '"' + "a " * n + 'a_token" !', _unchanged),
        (lambda n: '"' + "'a_token' " * n + "!", _unchanged),
        (lambda n: '"' + "'a': " * n + 'a_token" !', _unchanged),
        (lambda n: '"x-' + "a key " * n, _unchanged),
        # A key= value runs to a blank or a quote, through escapes and references; the
        # backslashes before a " end it, and the ones before a ' that does not close a
        # string do not.
        (lambda n: "?key=" + "\\/" * n + "!", lambda text: ("?key=[REDACTED]", 1)),
        (lambda n: "?key=" + "&#43;" * n, lambda text: ("?key=[REDACTED]", 1)),
        (lambda n: "?key=&#" + "0" * n, lambda text: ("?key=[REDACTED]", 1)),
        (lambda n: "?key=" + "\\" * n + '"', _unchanged),
        (lambda n: "?key=" + "\\'" * n + "!", lambda text: ("?key=[REDACTED]", 1)),
        # A list after a quoted name: the rest of the line.
        (lambda n: '"A_KEY": [' + "([" * n, lambda text: ('"A_KEY": "[REDACTED]"', 1)),
        (lambda n: '"A_KEY": [' + '{"a": ' * n, lambda text: ('"A_KEY": "[REDACTED]" ', 1)),
        # A literal before delimiters, then blank lines, then a line a bracket leads: one item.
        (
            lambda n: '"a_token": 1' + ", " * n + "\n" * n + "  }",
            lambda text: ('"a_token": "[REDACTED]"' + text[12:], 1),
        ),
        # A literal before a run of separators and opening brackets: the rest of the line.
        (lambda n: '"a_token": true,' + "[" * n + "x", lambda text: ('"a_token": "[REDACTED]"', 1)),
        (lambda n: '"a_token": true,' + "{ " * n, lambda text: ('"a_token": "[REDACTED]" ', 1)),
        (
            lambda n: '"a_token": true,' + "[] " * n + "x",
            lambda text: ('"a_token": "[REDACTED]"', 1),
        ),
    ],
    ids=[
        "header-blanks",
        "header-prefixes",
        "header-prefixes-after-punctuation",
        "header-names-after-punctuation",
        "headers-object-name",
        "env-blanks",
        "env-name",
        "env-names",
        "member-blanks",
        "member-line-breaks",
        "url-blanks",
        "env-underscores",
        "env-escaped-tabs",
        "env-object",
        "env-strings",
        "env-open-string",
        "env-quotes-inside-words",
        "env-members-unclosed",
        "env-members-closed",
        "env-opener-empty",
        "member-triple-open",
        "member-triple-closed",
        "triple-escaped-quotes",
        "member-breaks-before-separator",
        "rest-strings-before",
        "rest-strings-inside",
        "rest-escaped-newlines",
        "rest-inner-strings",
        "rest-apostrophes-before",
        "rest-shell-quotes",
        "member-name-unclosed",
        "member-name-no-separator",
        "member-name-other-quotes",
        "member-name-other-quotes-and-separators",
        "header-name-unclosed",
        "url-escaped-slashes",
        "url-references",
        "url-reference-unclosed",
        "url-backslashes-before-a-quote",
        "url-escaped-apostrophes",
        "list-nested-sequences",
        "list-nested-objects",
        "literal-before-blank-lines",
        "literal-before-openers",
        "literal-before-openers-and-blanks",
        "literal-before-empty-pairs",
    ],
)
def test_bundle_name_rules_scan_a_long_line_in_linear_time(build_pump, expect):
    """The name regexes, an object's span and the rest of a line are found in C (a regex
    scan and a search per value), so thread CPU holds them, not an instruction count."""
    from kiro_crew import diagnostics_bundle_names

    def reject(text: str) -> None:
        assert diagnostics_bundle_names.redact_names(text) == expect(text)

    assert_rejected_without_backtracking(reject, build_pump)


@pytest.mark.parametrize(
    ("build_pump", "expect"),
    [
        (lambda n: '"env": {' + "{" * n, _open_env),
        (lambda n: 'x A_KEY=("' * n, lambda text: ("x A_KEY=[REDACTED]", 1)),
        (lambda n: 'x A_KEY=$"x ' * n + '",', lambda text: ("x A_KEY=[REDACTED]", 1)),
        # A tag the shared pass wrote, then $ and a string that does not close.
        (lambda n: 'x A_KEY=[REDACTED]$"' * n, lambda text: ("x A_KEY=[REDACTED]", 0)),
        # A name in each string: the first one's value is the rest of the line.
        (lambda n: '"A_KEY=null", ' * n, lambda text: ('"A_KEY=[REDACTED] ', 1)),
        # After a quoted name in each JSON string, a string, a list and a call that do not
        # close: the first one runs to its record end, and the names after it are skipped.
        (
            lambda n: "{" + '"t": "\\"bot_token\\": \'null", ' * n + '"z": 1}',
            lambda text: ('{"t": "\\"bot_token\\": \\"[REDACTED]\\"', 1),
        ),
        (
            lambda n: "{" + '"t": "\\"bot_token\\": [\'null", ' * n + '"z": 1}',
            lambda text: ('{"t": "\\"bot_token\\": \\"[REDACTED]\\"', 1),
        ),
        (
            lambda n: "{" + '"t": "\\"bot_token\\": f(\'null", ' * n + '"z": 1}',
            lambda text: ('{"t": "\\"bot_token\\": \\"[REDACTED]\\"', 1),
        ),
        # A value of more than one item after a quoted name: the rest of the line.
        (
            lambda n: "{" + '"t": "\\"bot_token\\": null x", ' * n + '"z": 1}',
            lambda text: ('{"t": "\\"bot_token\\": \\"[REDACTED]\\"', 1),
        ),
        (lambda n: '"a_token": null x ' * n, lambda text: ('"a_token": "[REDACTED]" ', 1)),
        # Many env objects on one line: the first takes the rest of the line, and the ones
        # inside it are skipped.
        (
            lambda n: "{" + '"t": "env: {", ' * n + '"z": 1}',
            lambda text: ('{"t": "env: {[REDACTED]', 1),
        ),
        (
            lambda n: '"env": {' * n,
            lambda text: _unchanged(text) if text == '"env": {' else _open_env(text),
        ),
        (lambda n: '"env": {"a": "b"}, ' * n, _open_env),
        # Names on one JSON line, then a tail no name reads: a rule parses the line once,
        # where a parse per name would show in the thread-CPU ratio.
        (
            lambda n: "[" + '{"a_token": null}, ' * n + '"' + "0" * (200 * n) + '"]',
            lambda text: (text.replace(": null", ': "[REDACTED]"'), text.count(": null")),
        ),
        # Unquoted names with a tail: one per record, each searching its own record end, and
        # many on one line, where the first takes the rest and the others are skipped.
        (
            lambda n: ("02:09:54 INFO x: A_KEY=" + "x " * 16 + "y\n") * n,
            lambda text: (
                "02:09:54 INFO x: A_KEY=[REDACTED]\n" * text.count("\n"),
                text.count("\n"),
            ),
        ),
        (lambda n: ("A_KEY=" + "x " * 16 + "y ") * n, lambda text: ("A_KEY=[REDACTED] ", 1)),
        # Lists that do not close, one per line, and a value that runs on over many lines:
        # each runs to its record end in one walk, and the classifier is not asked.
        (lambda n: '"a_token": [\n' * n, lambda text: ('"a_token": "[REDACTED]"\n', 1)),
        (
            lambda n: '"a_token": {\n' + "{ ab12\n" * n,
            lambda text: ('"a_token": "[REDACTED]"\n', 1),
        ),
        # A literal before a pretty-printed member on each line, and before many blank lines.
        (
            lambda n: '  "a_token": 1,\n  "b": 2,\n' * n,
            lambda text: (text.replace(": 1,", ': "[REDACTED]",'), text.count("1,")),
        ),
        # Identifiers in one env object: each stays, the rest between them goes.
        (
            lambda n: '"env": {' + ('"K": "%s", ' % _KEY_ID) * n,
            lambda text: (
                '"env": {' + ("[REDACTED]" + _KEY_ID) * text.count("AKIA") + "[REDACTED] ",
                1,
            ),
        ),
    ],
    ids=[
        "env-nested-objects",
        "call-strings",
        "shell-strings",
        "shell-after-a-tag",
        "rest-names-in-strings",
        "quoted-string-per-string",
        "quoted-list-per-string",
        "quoted-call-per-string",
        "run-on-per-string",
        "run-on-names-one-line",
        "env-object-per-string",
        "env-nested-env-objects",
        "env-objects-one-line",
        "items-before-a-tail",
        "rest-names-per-line",
        "rest-names-one-line",
        "lists-open-per-line",
        "run-on-many-lines",
        "literal-before-a-member-per-line",
        "identifiers-in-an-env-object",
    ],
)
def test_bundle_value_readers_take_linear_work_on_a_long_line(build_pump, expect):
    """The value readers are a Python walk, so their work is counted in interpreter
    instructions, which coverage's tracer does not move; the ramp and the ratio hold the
    regex engine and the line-end search, which run in C."""
    from kiro_crew import diagnostics_bundle_names

    def reject(text: str) -> None:
        assert diagnostics_bundle_names.redact_names(text) == expect(text)

    assert_rejected_without_backtracking(reject, build_pump, budget_seconds=None)
    texts = [build_pump(n) for n in (1_000, 2_000, 3_000)]
    work = [_interpreter_work(lambda t=t: diagnostics_bundle_names.redact_names(t)) for t in texts]
    assert _linear_work(work), work


def test_bundle_shared_rules_take_linear_work_on_a_long_text():
    """A shared rule's match that starts in an earlier rule's value is passed over with one
    more search, which the instruction count bounds."""
    from kiro_crew import diagnostics_bundle_names

    def build(n: int) -> str:
        return "Cookie: a session_token=\nid_token: abcdef\n" * n

    def run(text: str) -> tuple[str, int]:
        return diagnostics_bundle_names.redact_names(text, diagnostics._EXTRA_REDACTIONS)

    assert run(build(2)) == ("Cookie: [REDACTED]\nid_token: [REDACTED]\n" * 2, 4)
    work = [_interpreter_work(lambda t=build(n): run(t)) for n in (1_000, 2_000, 3_000)]
    assert _linear_work(work), work


def test_bundle_shared_rules_keep_their_first_group():
    """The bundle replaces a shared rule's match past its first group, which each rule's
    replacement keeps, or writes again as ``Bearer ``, in ``diagnostics._scrub``."""
    for pattern, repl in diagnostics._EXTRA_REDACTIONS:
        assert pattern.groups == 1 and repl in (r"\1[REDACTED]", "Bearer [REDACTED]"), pattern


def test_bundle_name_rules_classify_each_span_once(monkeypatch):
    """Repeated member rules and the replacement pass share one Identifier scan per span."""
    from kiro_crew import diagnostics_bundle_names

    orig = diagnostics_bundle_names._identifiers
    calls: list[int] = []

    def counted(value: str) -> list[tuple[int, int]]:
        calls.append(len(value))
        return orig(value)

    monkeypatch.setattr(diagnostics_bundle_names, "_identifiers", counted)
    text = '"passphrase" = """' + '\\"""' * 50
    assert diagnostics_bundle_names.redact_names(text) == ('"passphrase" = "[REDACTED]"', 1)
    assert len(calls) == 1, calls
