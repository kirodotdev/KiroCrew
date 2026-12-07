import { describe, it, expect } from 'vitest'
import { EDITOR_MODE_TAGS, detectCodePaste, fenceCodePaste, insideOpenFence, startsWithFence, type CodePasteDecision } from '../components/composerCodePaste'
import { fenceLanguage } from '../pierre/PierreImpl'
import { FENCED_PYTHON, PYTHON_PASTE } from './codePasteSamples'
import { terminalCommand } from '../hooks/useTerminalCommand'

/* The detector's corpus: every prose and draft-context sample written against
   it, and the code samples that reach each rule. `expected` is `plain`,
   `fence` (untagged) or `fence:<tag>`. A code sample in a language the content rules do not score stays plain. */

interface Case {
  name: string
  expected: string
  text: string
  editorData?: string
  draftBeforeCaret?: string
}

const CASES: Case[] = [
  { name: 'LeetCode Python sample', expected: 'fence:python', text: PYTHON_PASTE },
  { name: 'VS Code TSX hint', expected: 'fence:tsx', editorData: '{"version":1,"mode":"typescriptreact"}', text: `export function Card() {
  return <section>Hello</section>
}
` },
  { name: 'Python', expected: 'fence:python', text: `from pathlib import Path

def read_name(path):
    value = Path(path).read_text()
    return value.strip()` },
  { name: 'TypeScript', expected: 'fence:typescript', text: `interface User {
  id: number
  name: string
}
type UserId = string` },
  { name: 'JavaScript', expected: 'fence:javascript', text: `const add = (
  a,
  b,
) => a + b;
module.exports = add;` },
  { name: 'Bash', expected: 'fence:bash', text: `#!/usr/bin/env bash
export MODE=release
for file in *.txt; do
  echo "$file"
done` },
  { name: 'JSON', expected: 'fence:json', text: `{
  "name": "demo",
  "enabled": true
}` },
  { name: 'Git diff', expected: 'fence:diff', text: `diff --git a/a.ts b/a.ts
--- a/a.ts
+++ b/a.ts
@@ -1 +1 @@
-old
+new` },
  { name: 'Python traceback', expected: 'fence', text: `Traceback (most recent call last):
  File "main.py", line 3, in <module>
    run()
ValueError: bad value` },
  { name: 'Java stack trace', expected: 'fence', text: `java.lang.IllegalStateException: bad
    at com.example.App.run(App.java:42)
    at com.example.App.main(App.java:10)` },
  { name: 'Server logs', expected: 'plain', text: `2026-11-30T10:00:00Z INFO server started
2026-11-30T10:00:01Z WARN cache cold
2026-11-30T10:00:02Z INFO request complete` },
  { name: 'Shell prompt session', expected: 'fence:bash', text: `$ npm test
$ npm run lint
$ npm run build` },
  { name: 'Output-heavy shell session', expected: 'plain', text: `$ npm test
PASS src/a.test.ts
Tests: 8 passed
Time: 1.2 s` },
  { name: 'Email headers and short body', expected: 'plain', text: `From: sam@example.com
To: team@example.com
Subject: Review request
Please review this today.` },
  { name: 'Prose paragraphs', expected: 'plain', text: `The release went smoothly this morning. Everyone completed their checks before the deadline.

The next deployment is scheduled for Thursday. We should review the rollback notes first.

Please add any concerns to the planning document.` },
  { name: 'Prose numbered list', expected: 'plain', text: `1. Open the settings page.
2. Choose the display section.
3. Save the preference.` },
  { name: 'Markdown notes', expected: 'plain', text: `# Release notes

## Changes
- Faster startup
- Better keyboard support

See [the guide](https://example.com/guide).` },
  { name: 'Markdown heading and bullets only', expected: 'plain', text: `# Sprint notes

- Review the open tasks
- Ask the team for estimates
- Schedule the next meeting` },
  { name: 'Slack thread copy', expected: 'plain', text: `Sam 10:02
Can someone check the deployment?

Jakob 10:04
I will review it after lunch.` },
  { name: 'LeetCode statement', expected: 'plain', text: `You are given an integer array hand where hand[i] is the value written on the ith card.

Return true if and only if the cards can be rearranged into groups of consecutive values.

Each group must contain exactly groupSize cards.` },
  { name: 'CSV table', expected: 'plain', text: `name,role,status
Sam,developer,active
Jakob,reviewer,away` },
  { name: 'Already fenced', expected: 'plain', text: `\`\`\`python
print("hello")
print("world")
\`\`\`` },
  { name: 'Inside open fence', expected: 'plain', draftBeforeCaret: `Question:
\`\`\`python
`, text: PYTHON_PASTE },
  { name: 'Inside blockquoted open fence', expected: 'plain', draftBeforeCaret: `> \`\`\`python
> `, text: PYTHON_PASTE },
  { name: 'Inside backtick fence after tilde line', expected: 'plain', draftBeforeCaret: `\`\`\`python
~~~
`, text: PYTHON_PASTE },
  { name: 'Inside four-tick fence after short closer', expected: 'plain', draftBeforeCaret: `\`\`\`\`python
\`\`\`
`, text: PYTHON_PASTE },
  { name: 'Single line command', expected: 'plain', text: `npm run build` },
  { name: 'Two-line snippet', expected: 'plain', text: `const x = 1;
console.log(x);` },
  { name: 'Markdown table', expected: 'plain', text: `| Name | Status |
| --- | --- |
| API | Green |` },
  { name: 'Contact card labels', expected: 'plain', text: `Name: Sam Rivera
Role: Software developer
Status: Available` },
  { name: 'Meeting agenda labels', expected: 'plain', text: `Topic: Launch readiness
Owner: Release team
Date: Thursday
Room: Atlas` },
  { name: 'Markdown task list with link', expected: 'plain', text: `# Checklist
- [ ] Review [the issue](https://example.com/issue)
- [ ] Ask for approval
- [ ] Merge after checks` },
  { name: 'Lowercase key: value notes', expected: 'plain', text: `name: sam
role: developer
status: away
office: berlin` },
  { name: 'Meeting agenda with nested bullets', expected: 'plain', text: `agenda:
  - intro
  - budget review
notes:
  - bring the q3 numbers
  - book a room` },
  { name: 'Email with greeting and sign-off', expected: 'plain', text: `Hi Jakob,

Thanks for the review yesterday. I pushed the fixes you asked for and the build is green again.

Could you take another look when you have a minute?

Thanks,
Sam` },
  { name: 'Postal address block', expected: 'plain', text: `Sam Rivera
12 Main Street
10115 Berlin
Germany` },
  { name: 'Recipe steps', expected: 'plain', text: `1. Preheat the oven to 180C.
2. Mix the flour, sugar and butter in a bowl.
3. Bake for 25 minutes, then let it cool.
4. Serve with cream;` },
  { name: 'Teams chat log copy', expected: 'plain', text: `[10:02] Sam Rivera
hey, can you check the build?
[10:04] Jakob
sure, give me 5 min
[10:09] Jakob
looks good now` },
  { name: 'Poem with semicolons', expected: 'plain', text: `The tide comes in;
the tide goes out;
and every stone remembers;
what the water knew;` },
  { name: 'LeetCode problem statement', expected: 'plain', text: `Alice has some number of cards and she wants to rearrange the cards into groups so that each group is of size groupSize, and consists of groupSize consecutive cards.

Example 1:

Input: hand = [1,2,3,6,2,3,4,7,8], groupSize = 3
Output: true
Explanation: Alice's hand can be rearranged as [1,2,3],[2,3,4],[6,7,8]

Constraints:

1 <= hand.length <= 10^4
0 <= hand[i] <= 10^9
1 <= groupSize <= hand.length` },
  { name: 'Jira ticket copy', expected: 'plain', text: `PANOTB-2668: Move the image jobs to Glue 5.1
Status: In Progress
Assignee: Sam Rivera
Priority: High
Description:
The jobs still run on Glue 4.0, which loses support next quarter.` },
  { name: 'Numbered how-to with colons', expected: 'plain', text: `1. Open Settings: click the gear in the top right.
2. Choose Chat: it is the second item.
3. Turn on Show Pasted Text in Full: the switch turns blue.` },
  { name: 'Markdown table with alignment', expected: 'plain', text: `| Job | Runtime | Status |
|:----|:-------:|-------:|
| rectify | 4m | ok |
| publish | 1m | failed |` },
  { name: 'CSV with quoted fields', expected: 'plain', text: `"id","title","owner"
"1","Fix login","sam"
"2","Ship the release, then announce it","jakob"` },
  { name: 'Prose that uses code words', expected: 'plain', text: `We should import the data from the old system first.
Then select the rows from the table and return them to the client.
If that fails we retry once and log the error for the team.` },
  { name: 'Lowercase if/while prose with indentation', expected: 'plain', text: `if you get a chance:
  call the vendor about the invoice
while you are there:
  pick up the new badge
for each item in the list: check it twice` },
  { name: 'Release notes with labels', expected: 'plain', text: `Fixed: the login page no longer freezes;
Added: a dark theme for the settings page;
Changed: the export button moved to the top bar;` },
  { name: 'Commit message', expected: 'plain', text: `fix(chat): keep the paste chip after a reload

The queued send never carried the paste blocks, so the row came back
as full text on another device.` },
  { name: 'npm install output, no prompts', expected: 'plain', text: `added 312 packages, and audited 313 packages in 9s
48 packages are looking for funding
  run npm fund for details
found 0 vulnerabilities` },
  { name: 'Instructions that name commands', expected: 'plain', text: `Run npm install first.
Then run npm test and wait for it to finish.
If it fails, ping me with the output.` },
  { name: 'Shopping list', expected: 'plain', text: `- milk
- eggs
- bread
- coffee` },
  { name: 'Status update with braces in prose', expected: 'plain', text: `Status for this week {draft}
The migration is done for the eu region.
The us region starts on Monday (after the freeze).
}` },
  { name: 'VS Code markdown mode', expected: 'plain', editorData: '{"version":1,"id":"x","isFromEmptySelection":false,"isBlock":false,"multicursorText":null,"mode":"markdown"}', text: `# Notes

Some thoughts about the release.
- ship on Thursday` },
  { name: 'VS Code plaintext mode with prose', expected: 'plain', editorData: '{"version":1,"id":"x","isFromEmptySelection":false,"isBlock":false,"multicursorText":null,"mode":"plaintext"}', text: `Remember to send the report.
Call the bank on Friday.
Book the flights for March.` },
  { name: 'VS Code plaintext mode with Python', expected: 'fence:python', editorData: '{"version":1,"id":"x","isFromEmptySelection":false,"isBlock":false,"multicursorText":null,"mode":"plaintext"}', text: PYTHON_PASTE },
  { name: 'VS Code unmapped mode with Python', expected: 'fence:python', editorData: '{"version":1,"id":"x","isFromEmptySelection":false,"isBlock":false,"multicursorText":null,"mode":"my-dsl"}', text: PYTHON_PASTE },
  { name: 'Malformed editor data with Python', expected: 'fence:python', editorData: '{not json', text: PYTHON_PASTE },
  { name: 'Editor data version 2 with Python', expected: 'fence:python', editorData: '{"version":2,"mode":"go"}', text: PYTHON_PASTE },
  { name: 'VS Code go mode', expected: 'fence:go', editorData: '{"version":1,"id":"x","isFromEmptySelection":false,"isBlock":false,"multicursorText":null,"mode":"go"}', text: `x := 1
y := 2
fmt.Println(x + y)` },
  { name: 'VS Code kotlin mode', expected: 'fence:kotlin', editorData: '{"version":1,"id":"x","isFromEmptySelection":false,"isBlock":false,"multicursorText":null,"mode":"kotlin"}', text: `data class User(val id: Int, val name: String)

fun main() {
  println(User(1, "Ada"))
}` },
  { name: 'VS Code hint inside an open fence', expected: 'plain', editorData: '{"version":1,"id":"x","isFromEmptySelection":false,"isBlock":false,"multicursorText":null,"mode":"python"}', draftBeforeCaret: `\`\`\`
`, text: PYTHON_PASTE },
  { name: 'JavaScript with console and arrow', expected: 'fence:javascript', text: `const total = items.reduce((sum, item) => sum + item.price, 0);
console.log(total);
if (total > 100) {
  applyDiscount();
}` },
  { name: 'Python with comment lines', expected: 'fence:python', text: `# Count the words in a file.
# Return the most common one.
from collections import Counter

def top_word(path):
    words = open(path).read().split()
    return Counter(words).most_common(1)[0]` },
  { name: 'Node stack trace', expected: 'fence', text: `TypeError: Cannot read properties of undefined (reading 'id')
    at getUser (/app/src/users.js:12:19)
    at /app/src/server.js:40:5` },
  { name: 'Paste with its own tilde fence', expected: 'plain', text: `Here is the code:
~~~
print("hi")
~~~` },
  { name: 'Inside a quoted fence, caret on a quote line', expected: 'plain', draftBeforeCaret: `Look:
> \`\`\`
> x = 1
> `, text: PYTHON_PASTE },
  { name: 'After a closed quoted fence', expected: 'fence:python', draftBeforeCaret: `> \`\`\`
> x = 1
> \`\`\`

`, text: PYTHON_PASTE },
  { name: 'After a quote ended the quoted fence', expected: 'fence:python', draftBeforeCaret: `> \`\`\`
> x = 1
back to normal text
`, text: PYTHON_PASTE },
  { name: 'After a closed four-tick fence', expected: 'fence:python', draftBeforeCaret: `\`\`\`\`md
\`\`\`
\`\`\`\`
`, text: PYTHON_PASTE },
  { name: 'Backtick info string with a backtick is not a fence', expected: 'fence:python', draftBeforeCaret: `\`\`\` not \`a\` fence
`, text: PYTHON_PASTE },
  { name: 'CRLF Python', expected: 'fence:python', text: `class Solution:\r
    def isNStraightHand(self, hand, groupSize):\r
        if len(hand) % groupSize:\r
            return False\r
\r
        count = Counter(hand)\r
        hand.sort()\r
        for num in hand:\r
            if count[num]:\r
                for i in range(num, num + groupSize):\r
                    if not count[i]:\r
                        return False\r
                    count[i] -= 1\r
        return True` },
  { name: 'Chat lines that open with tool names', expected: 'plain', text: `git status looks weird again
npm install hangs on my machine
docker is down too` },
  { name: 'Flow notes with arrows', expected: 'plain', text: `login => dashboard
dashboard => settings
settings => logout` },
  { name: 'Lowercase return/self/print prose', expected: 'plain', text: `return the books by friday
self.care matters this week
print the tickets before you go` },
  { name: 'Shouted SQL-ish words in prose', expected: 'plain', text: `SELECT YOUR SEAT FROM THE MAP BELOW
OR CALL US ON THE HOTLINE
AND WE WILL BOOK IT FOR YOU` },
  { name: 'Timed agenda with semicolons', expected: 'plain', text: `10:00 intro;
10:15 budget;
10:45 questions;
11:00 close;` },
  { name: 'Package delivery notes', expected: 'plain', text: `package arrived
package opened
package returned` },
  { name: 'Email with parenthetical lines', expected: 'plain', text: `Dear team,
please find the report attached (see page 3)
the numbers are final (pending audit)
regards,` },
  { name: 'Lowercase type notes', expected: 'plain', text: `name: string of the user
age: number of years
notes: anything else` },
  { name: 'Support ticket fields with sentence values', expected: 'plain', text: `Customer: Northwind Traders
Impact: Users cannot finish checkout
Observed: The page returns to the cart
Expected: The order confirmation should appear
Priority: High` },
  { name: 'Support ticket reproduction steps', expected: 'plain', text: `Steps to reproduce:
1. Open the billing page.
2. Choose the annual plan.
3. Press Continue.
The page stays on the same screen.` },
  { name: 'Error message explained in prose', expected: 'plain', text: `The upload failed with error: Request body too large.
This happens only for videos longer than ten minutes.
Smaller files complete normally.
Can we raise the limit for this route?` },
  { name: 'Browser error report prose', expected: 'plain', text: `Error: The page became unresponsive.
Location: Settings > Accounts
Action: I clicked Connect twice.
Result: The spinner stayed visible until I refreshed.` },
  { name: 'Release notes with labels again', expected: 'plain', text: `Release: November update
Highlights: Faster search and clearer notifications
Fixed: The sidebar no longer jumps while loading
Known issue: Export may take several minutes` },
  { name: 'Release notes bullets', expected: 'plain', text: `Version 4.8
- Added keyboard navigation to the results table
- Fixed a delay when opening large chats
- Updated translations for the settings page` },
  { name: 'LeetCode statement with labelled examples', expected: 'plain', text: `Given an array of integers nums, return the length of the longest increasing subsequence.

Input: nums = [10,9,2,5,3,7,101,18]
Output: 4
Explanation: The longest increasing subsequence is [2,3,7,101].
Constraints: 1 <= nums.length <= 2500` },
  { name: 'LeetCode graph statement', expected: 'plain', text: `You are given n rooms connected by one-way doors.
Input: rooms = [[1],[2],[3],[]]
Output: true
Return true when every room can be visited from room zero.` },
  { name: 'Slack copy with timestamps and reactions', expected: 'plain', text: `Mina  9:14 AM
The deploy is complete in Europe.
2 replies
Omar  9:18 AM
Thanks, I will check the dashboard now.
:thumbsup: 3` },
  { name: 'Slack incident thread with status labels', expected: 'plain', text: `Lee  11:02 AM
Status: Investigating elevated latency
Lee  11:11 AM
Update: The queue is draining normally again
Sam  11:15 AM
Owner: Payments on-call` },
  { name: 'Config-like product requirements', expected: 'plain', text: `Theme: Use the system preference by default
Spacing: Keep the current compact layout
Navigation: Put the new link beside Settings
Accessibility: Preserve keyboard focus after saving` },
  { name: 'Config-like event invitation', expected: 'plain', text: `Event: Architecture review
Date: December 4
Time: 10:30 AM
Room: Atlas
Host: Platform team` },
  { name: 'Pseudo-code prose with arrows', expected: 'plain', text: `First read the account settings.
Then compare the saved region with the requested region.
If they differ, ask the user to confirm the change.
Finally save the choice and return to the previous page.` },
  { name: 'Pseudo-code numbered workflow', expected: 'plain', text: `1. Receive an order.
2. Check whether payment succeeded.
3. If payment failed, notify the buyer.
4. Otherwise send the order to fulfilment.` },
  { name: 'Math derivation', expected: 'plain', text: `Let f(x) = x^2 + 2x + 1.
Then f'(x) = 2x + 2.
At x = 3, the slope is 8.
Therefore the tangent line is y = 8x - 15.` },
  { name: 'Probability notation', expected: 'plain', text: `P(A | B) = P(A and B) / P(B)
P(B) = 0.5
P(A and B) = 0.2
So P(A | B) = 0.4` },
  { name: 'List of file paths', expected: 'plain', text: `/workspace/src/main.ts
/workspace/src/config.ts
/workspace/test/main.test.ts
/workspace/package.json` },
  { name: 'Windows file paths', expected: 'plain', text: `C:\\Users\\dev\\project\\src\\main.cs
C:\\Users\\dev\\project\\src\\App.cs
C:\\Users\\dev\\project\\tests\\AppTests.cs` },
  { name: 'Git log oneline', expected: 'plain', text: `a81c940 fix composer focus after send
74ed901 add narrow viewport coverage
630ca20 update release notes
114f210 merge pull request 218` },
  { name: 'Git log decorated', expected: 'plain', text: `commit a81c940d6c3a
Author: Pat Example <pat@example.com>
Date: Mon Nov 30 10:00:00 2026 +0100

    Fix composer focus after send` },
  { name: 'Terminal prompt with one command and prose output', expected: 'plain', text: `$ kirocrew doctor
Checking the local gateway...
No configuration problems were found.
The dashboard is ready.` },
  { name: 'Terminal prompt with multiline error output', expected: 'plain', text: `$ npm run build
Build failed.
The bundle is larger than the configured limit.
See the report above for details.` },
  { name: 'HTTP response summary', expected: 'plain', text: `Status: 503 Service Unavailable
Retry-After: 30
Request ID: req-1234
The service is temporarily overloaded.` },
  { name: 'Meeting transcript labels', expected: 'plain', text: `Alex: We should keep the first version small.
Riley: I agree with that approach.
Alex: Let us measure false positives before launch.
Riley: I will prepare the sample set.` },
  { name: 'Actual Python dataclass', expected: 'fence:python', text: `from dataclasses import dataclass

@dataclass
class User:
    name: str
    active: bool

    def label(self):
        return self.name` },
  { name: 'Actual JavaScript async function', expected: 'fence:javascript', text: `async function loadUser(id) {
  const response = await fetch(\`/users/\${id}\`);
  const user = await response.json();
  return user;
}` },
  { name: 'C# record (not java)', expected: 'plain', text: `public record User(string Name, bool Active);

public static string Label(User user)
{
    return user.Name;
}` },
  { name: 'Nested lowercase project notes', expected: 'plain', text: `project:
  owner: platform team
  deadline: friday
status: at risk` },
  { name: 'Nested lowercase incident notes', expected: 'plain', text: `incident:
  owner: payments on-call
  impact: checkout delayed
status: investigating` },
  { name: 'Inside a list-indented open fence', expected: 'plain', draftBeforeCaret: `- example:
    \`\`\`python
`, text: PYTHON_PASTE },
  { name: 'Inside a four-space open fence', expected: 'plain', draftBeforeCaret: `Look at this:
    \`\`\`python
`, text: PYTHON_PASTE },
  { name: 'Inside a fence opened on a list marker', expected: 'plain', draftBeforeCaret: `1. \`\`\`python
`, text: PYTHON_PASTE },
  { name: 'After a closed list-indented fence', expected: 'fence:python', draftBeforeCaret: `- example:
    \`\`\`python
    x = 1
    \`\`\`
`, text: PYTHON_PASTE },
  { name: 'Inside a fence after an over-indented closer', expected: 'plain', draftBeforeCaret: `\`\`\`python
x = 1
    \`\`\`
`, text: PYTHON_PASTE },
  { name: 'All-blank paste', expected: 'plain', text: `
   
\t

` },
  { name: 'Paste with a list-indented fence of its own', expected: 'plain', text: `- run this:
    \`\`\`bash
    npm test
    \`\`\`` },
  { name: 'Two shell prompts with short output', expected: 'fence:bash', text: `$ cd website
$ npm ci
$ npm test` },
  { name: 'Shell script with shebang', expected: 'fence:bash', text: `#!/usr/bin/env bash
set -euo pipefail
npm ci
npm test` },
  { name: 'Command list without prompts', expected: 'plain', text: `git fetch upstream main
git rebase upstream/main
git push origin feature` },
  { name: 'Prices with dollar signs', expected: 'plain', text: `$ 12 for lunch on Monday with the team.
$ 40 for the taxi back from the airport.
$ 8 for coffee.` },
  { name: 'Unified diff without a git header', expected: 'fence:diff', text: `--- a/app.py
+++ b/app.py
@@ -1,2 +1,2 @@
-print("hi")
+print("hello")` },
  { name: 'After a bare quote prefix', expected: 'plain', draftBeforeCaret: `See this:
> `, text: PYTHON_PASTE },
  { name: 'After quoted text on the caret line', expected: 'fence:python', draftBeforeCaret: '> Why does this fail? ', text: PYTHON_PASTE },
  { name: 'After a bare list marker', expected: 'plain', draftBeforeCaret: `Steps:
- `, text: PYTHON_PASTE },
  { name: 'After a bare numbered marker in a quote', expected: 'plain', draftBeforeCaret: '> 1. ', text: PYTHON_PASTE },
  { name: 'After a list item with text', expected: 'fence:python', draftBeforeCaret: '- run this ', text: PYTHON_PASTE },
]

const label = (decision: CodePasteDecision) =>
  decision.fence ? `fence${decision.tag ? `:${decision.tag}` : ''}` : 'plain'

describe('detectCodePaste', () => {
  it.each(CASES)('$name: $expected', ({ text, editorData, draftBeforeCaret, expected }) => {
    expect(label(detectCodePaste(text, { editorData, draftBeforeCaret }))).toBe(expected)
  })

  it('scores only the first 400 lines', () => {
    const code = Array.from({ length: 399 }, (_, i) => `    print(values[${i}])`)
    const prose = Array.from({ length: 200 }, () => 'This line is a plain sentence written in prose.')
    const text = ['def show(values):', ...code, ...prose].join('\n')
    expect(label(detectCodePaste(text))).toBe('fence:python')
  })

  it('stays plain when a fence follows the first 400 lines', () => {
    const code = Array.from({ length: 450 }, (_, i) => `    print(values[${i}])`)
    const text = ['def show(values):', ...code, '```', 'not code', '```'].join('\n')
    expect(label(detectCodePaste(text))).toBe('plain')
  })
})

/* Adversarial lines for the detector's patterns. The two import lines make
   the Python scorer reach its shape pass. Each line is long enough that a
   pattern which backtracks on it super-linearly runs for over a minute, far
   past the test timeout, while the linear patterns read it in milliseconds.
   No elapsed time is read: the test timeout is the bound. */
describe('detectCodePaste on adversarial lines', () => {
  const N = 256_000
  const ROWS: Array<[string, () => string, string]> = [
    ['keyword operands after if', () => 'if x' + ' not in not'.repeat(28) + '!', 'plain'],
    ['a run of closing brackets', () => ')'.repeat(N) + '!', 'fence:python'],
    ['def with a blank return annotation', () => 'def f() ->' + ' '.repeat(N), 'fence:python'],
    ['def with repeated arrows', () => 'def f(' + ')->'.repeat(N / 4), 'fence:python'],
    ['class name then blanks', () => 'class A' + ' '.repeat(N), 'fence:python'],
    ['for loop with a blank iterable', () => 'for a in' + ' '.repeat(N), 'fence:python'],
    ['import then blanks', () => 'import' + ' '.repeat(N), 'fence:python'],
    ['function then blanks', () => 'function' + ' '.repeat(N), 'fence:python'],
    ['interface extends then blanks', () => 'interface A extends' + ' '.repeat(6000) + 'x', 'fence:python'],
    ['typed field then blanks', () => 'a: string' + ' '.repeat(N) + 'x', 'fence:python'],
    ['repeated Promise return types', () => '): Promise<'.repeat(N / 4), 'fence:python'],
    ['a backtick run before a line separator', () => '`'.repeat(N) + '\u2028', 'plain'],
    ['a tilde run before a paragraph separator', () => '- ' + '~'.repeat(N) + '\u2029x', 'plain'],
  ]
  const paste = (line: string) => ['import os', 'import sys', line].join('\n')

  it.each(ROWS)('%s', (_name, line, expected) => {
    expect(label(detectCodePaste(paste(line())))).toBe(expected)
  })

  it.each([
    ['startsWithFence', () => startsWithFence('`'.repeat(N) + '\u2028')],
    ['insideOpenFence', () => insideOpenFence('`'.repeat(N) + '\u2028\n')],
  ] as const)('%s on a fence run before a line separator', (_name, run) => {
    expect(run()).toBe(true)
  })
})

describe('insideOpenFence', () => {
  it.each([
    ['', false],
    ['```python\n', true],
    ['```python\nx = 1\n```\n', false],
    ['> ```\n> x\n> ', true],
    ['> ```\n> x\nback in prose\n', false],
    ['````\n```\n', true],
    ['~~~\n```\n', true],
    ['- item\n    ```python\n', true],
    ['```python\nx = 1\n    ```\n', true],
  ])('%j -> %s', (draft, open) => {
    expect(insideOpenFence(draft)).toBe(open)
  })
})

describe('insideOpenFence review regressions', () => {
  it('examines an unquoted fence opener on the line that ends a quoted fence', () => {
    const draft = '> ```\n> example\n```python\n'

    expect(insideOpenFence(draft)).toBe(true)
    expect(detectCodePaste(PYTHON_PASTE, { draftBeforeCaret: draft })).toEqual({
      fence: false,
      reason: 'inside-fence',
    })
  })
})

describe('fenceCodePaste', () => {
  it('wraps code in a fence carrying its tag', () => {
    expect(fenceCodePaste(PYTHON_PASTE)).toBe(FENCED_PYTHON)
  })

  it('leaves the tag off an untagged fence', () => {
    const trace = 'Traceback (most recent call last):\n  File "a.py", line 1, in <module>\nValueError: boom'
    expect(fenceCodePaste(trace)).toBe(`\`\`\`\n${trace}\n\`\`\``)
  })

  it('stores LF line ends and adds no second newline before the closer', () => {
    expect(fenceCodePaste('def f():\r\n    return 1\r\n\r\nprint(f())\r\n'))
      .toBe('```python\ndef f():\n    return 1\n\nprint(f())\n```')
  })

  it('returns null for text that stays plain', () => {
    expect(fenceCodePaste('Please review this today.\nThanks,\nSam')).toBeNull()
  })
})

describe('EDITOR_MODE_TAGS', () => {
  it.each([...new Set(EDITOR_MODE_TAGS.values())])('%s resolves to a highlighter language', tag => {
    expect(fenceLanguage(tag)).not.toBe('text')
  })
})

describe('detectCodePaste in a terminal draft', () => {
  /* Each sample fences in a chat draft; after a `! ` prefix it is a shell
     command and stays as pasted. */
  const SAMPLES: Array<[string, string, string | undefined, string]> = [
    ['Python', PYTHON_PASTE, undefined, 'fence:python'],
    ['a shellscript editor hint', 'cd website\nnpm ci\nnpm test', '{"version":1,"mode":"shellscript"}', 'fence:bash'],
    ['a two-prompt shell session', '$ cd website\n$ npm ci\n$ npm test', undefined, 'fence:bash'],
    ['a JSON body', '{\n  "name": "kiro",\n  "id": 1\n}', undefined, 'fence:json'],
  ]
  const PREFIXES = ['! ', '!\n', "  ! curl -d '", '! cat <<EOF\n']

  it.each(SAMPLES)('fences %s in a chat draft', (_name, text, editorData, expected) => {
    expect(label(detectCodePaste(text, { editorData, draftBeforeCaret: 'Why?\n' }))).toBe(expected)
  })

  it.each(PREFIXES.flatMap(draft => SAMPLES.map(([name, text, editorData]) => [draft, name, text, editorData] as const)))(
    'keeps a paste after %j plain for %s',
    (draft, _name, text, editorData) => {
      expect(detectCodePaste(text, { editorData, draftBeforeCaret: draft })).toEqual({ fence: false, reason: 'terminal-command' })
    },
  )

  it.each(['!important\n', '![x](a.png)\n'])('still fences after a %j line', draft => {
    expect(label(detectCodePaste(PYTHON_PASTE, { draftBeforeCaret: draft }))).toBe('fence:python')
  })

  /* The inputs of terminalCommand's own parse table: the paste rule refuses
     exactly the drafts the composer runs as terminal commands. */
  it.each([
    '! pwd', '  ! printf "$HOME\\n" | cat', '!\npwd\nls', '! echo tail\\ ', '! pwd \t\n', '!', '! \t\n ',
    '!!', '!important', '![image](photo.png)', 'say ! pwd',
  ])('refuses %j exactly when terminalCommand parses it', draft => {
    const refused = detectCodePaste(PYTHON_PASTE, { draftBeforeCaret: draft }).reason === 'terminal-command'
    expect(refused).toBe(terminalCommand(draft) !== null)
  })
})

describe('a prose line ended by a non-Latin mark', () => {
  const code = `def load(path):
    with open(path) as handle:
        return json.load(handle)
`
  /* Three code lines and one six-word prose line: the prose share passes the cap, so
     the paste stays plain in every script, as it does in English. */
  it.each([
    ['English', 'This helper reads the whole settings file into memory at once.'],
    ['Hindi', 'यह सहायक पूरी सेटिंग्स फ़ाइल को एक साथ मेमोरी में पढ़ता है।'],
    ['Urdu', 'یہ مددگار پوری سیٹنگز فائل کو ایک ساتھ میموری میں پڑھتا ہے۔'],
    ['Arabic', 'هل يقرأ هذا المساعد ملف الإعدادات كله في الذاكرة مرة واحدة؟'],
  ])('keeps a %s explanation under code as plain text', (_language, sentence) => {
    expect(detectCodePaste(code + sentence, {}).fence).toBe(false)
  })
})
