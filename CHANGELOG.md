# Changelog

All notable changes to KiroCrew are documented in this file.

## [0.19.0] - 2026-12-31

When Kiro gets too many requests at once, your chats now wait and try again by themselves instead of stopping with an error. Most settings also apply without a restart of Kiro Crew. In our test, half of the Bot chats appeared within about 0.2 seconds, down from 5.2 seconds.

### Chats go on after Kiro's rate limit

Kiro refuses requests for a while when you send too many in a short time, for example from many chats at once. Your Kiro chats and agents now pause together before they try again, and messages you type in the dashboard go first. If the limit cuts off a reply, the agent can continue it.

- **In our test**: we started 44 chats together, and Kiro refused some requests, but all 44 chats answered. With the shared wait, all 44 finished in 121 to 165 seconds. Without it, one run took 94 seconds.
- **What you see**: a chat can show "You reached Kiro's rate limit. Trying again in 20 s." If Kiro keeps refusing a message you typed in the dashboard, by default the chat stops trying after 15 minutes. Then press Resume.
- **Turn it off**: the shared wait is on by default. To turn it off, run `kirocrew config set agent.request_limit_gate false` in a terminal on the Kiro Crew computer.

### Change settings without a restart

Kiro Crew now marks 38 settings as needing a full restart, down from 110. When a setting restarts only one part, a label beside it names that part. If that part is the agent, it finishes its reply first.

### Faster chats and searches

- **Bots**: on the Bots page, we opened the chats of 21 Bots one after another. Half of the chats appeared within about 0.2 seconds, down from 5.2 seconds.
- **Very long chats**: with its agent at work, our test chat opened in about 0.1 seconds, down from 1.6 to 1.7 seconds.
- **Search in Knowledge**: in our test, agents in 20 chats searched Knowledge at the same time. 95% of the searches were done within about half a second, down from about 70 seconds. Each chat that searched used about 600 MB less memory.

### Decide about steps that Kiro finds unsafe

- **You decide**: in a chat set to Approve for me, Kiro used to refuse steps it found unsafe, such as a message to another person. Now a card tells you why, and you approve or reject the step.
- **Teach the agent when you say no**: open Reject, write your reason, tick Remember this and choose Reject once. Kiro Crew saves the reason for later chats. In a Bot chat, it saves the lesson for that Bot.
- **A reason from Slack**: when an approval card in Slack has a Deny with reason button, press it to tell the agent why.

### Ask the agent to change a setting

You can now approve a change of settings in Slack and Discord, not only in the dashboard. For example, ask "make your answers more detailed" or "shorter". If the setting can change that way, the agent shows the change on a card, and nothing changes until you approve it.

- **In Slack and Discord**: the card appears in the conversation where you asked. If it has no Apply button, approve it in the dashboard. Only you, the owner, can answer it.
- **Changes that need a restart**: settings that need a restart now share one card, even if you asked in different chats. The card lists the work that would stop, and its button applies all of them and restarts Kiro Crew.

### Start and manage chats

- **Try another way in a copy**: on the Kiro Crew computer, open a chat in the top folder of a git project with at least one commit (saved version). In the More menu of a reply, choose Fork into a new folder. The new chat gets its own copy of the last commit, without changes you have not committed.
- **Favorites**: under Settings > Chat > Favorite sessions, save a chat setup with the Bot or agent, the model and the other choices you often use. Then press the arrow beside New and pick your setup under New chat with favorite.
- **Planned returns in one list**: after you ask the agent to come back to a chat later, press the 🎯 button in the message box. Choose Run now, or open More to pause or remove it.

### See and reduce what a chat uses

- **What this chat cost**: open Crew log in the chat's side panel and look for Spend since first turn. The total includes the costs from before and after you switch the model.
- **Shorten what the agent reads**: after a reply ends, press the ring below the message box that shows how full the chat is, and choose Compact now. You still see all messages, but the agent keeps only a summary. You cannot undo this.

### Open your local site from the chat

In your own dashboard chat on the Kiro Crew computer, write or say "open localhost:5173" while the agent is not working. The agent's browser can then open it for this chat without a change in Settings. To allow an address in all chats, add it under Settings > Browser > More > Local addresses for the Preview tab and Kiro's browser.

### Choose what runs your agents

A harness is the program that runs your agents, such as Kiro Agent or Claude Code. Under Settings > Agent Harness, you can now choose it for new chats and for each Bot on one page. After you change Default harness, a Bot without its own choice starts fresh at your next message, and its earlier messages stay on the screen.

### Sign in without a code

Under Settings > Kiro account, choose AWS Builder ID or Company SSO and sign in through your browser. On the Kiro Crew computer, you can now usually finish without a code. On another computer, you use a code as before.

### Ask Kiro Crew on a Mac (Preview)

By default, new chats in Ask Kiro Crew can now run commands without asking you. To try it in the Mac desktop app that runs your Kiro Crew, turn on Ask Kiro Crew under Settings > Developer > Feature Previews and complete Set up Computer Use under Settings > Computer Use. Then choose Ask Kiro Crew from the Kiro Crew icon in the menu bar.

- **New defaults**: new chats there use Approve for me, so steps that Kiro finds safe run without a question. To be asked more often, choose Normal under Settings > Computer Use > Ask Kiro Crew > Approval mode for new chats. When Claude Sonnet 5.6 is in your account's list of models, new chats also use it with low reasoning effort. The first chat after a new sign-in can still use your usual model. You can change the model and the effort below the message box when you open that chat in the dashboard.
- **Hands-free voice**: while it listens, it now sends what it hears to the agent without the word "Kiro", also after a long pause. This includes the words of people near you. To end it, press Stop listening, or press Escape twice in the panel while it reads a reply aloud.
- **Jobs that wait for your Mac**: you can now also ask for work every hour. If your Mac is locked or asleep at the clock time you set for a job, the job runs once if it can start within 4 hours. Otherwise it skips that run.

### Computer Use checks its actions

When the agent clicks or types in an app, it now looks at the window again to see whether that worked. It can also see whether a switch or a check box is on. To use this, complete Set up Computer Use under Settings > Computer Use.

### More previews to try (Preview)

Turn these on under Settings > Developer > Feature Previews.

- **Decision cards**: a Bot can ask you to choose between up to four answers. On a phone, tap the count near the top. The card opens at the bottom of the main dashboard.
- **Link peeks**: hold the mouse pointer over a chat link to a line in a local file, and you see the lines around it.

### For people who write programs and apps

- **Crew API**: with the owner's sign-in, your program can now change seven settings, manage the MCP servers of a Bot and attach the owner's uploaded files to a message. It can also queue messages and take them back before they run.
- **Apps**: a scheduled job of an app can now call the app's own `on_schedule` function directly, without an agent or a separate script. On the app's page, you can also approve the tools it may use on services you connected.

### Notable fixes

**Chat and voice.** When your computer's own voices read a Chinese, Japanese or Korean reply aloud, Kiro Crew picks one that speaks the language if there is one. If Kiro Agent gets no answer from Kiro while it starts, Kiro Crew tries again with a new agent. In a chat that you opened in its own desktop window, you can now press + and choose Screenshot.

**MCP servers.** When you change one shared server under Settings > Connections & MCP > MCP Servers, tools of the other servers normally keep running. Adding the first shared server or removing the last one can still interrupt your chats.

**Schedule.** A job form keeps your text when you open Logs or press Pause or Run Now. In a terminal, `kirocrew cron list` no longer shows a failure for a run that you cancelled.

**Scripts from Windows editors.** On a Mac or Linux, a hook or a scheduled command that starts a script by its path now checks the script's first line. A Windows line ending or a hidden mark at the start (BOM) stops the script, and the message says to convert the file, for example with `dos2unix`. If the hook checks a tool before it runs, the tool stays blocked until you convert the file or turn off the hook.

**Desktop app and apps.** The desktop app asks before you quit with an unsaved edit in a chat file or the Bot editor. If the update of an installed app stops halfway, Kiro Crew brings back the earlier version of that app the next time Kiro Crew starts.

**On a phone.** Zoom Level under Settings > Display > Appearance now scales the whole page. You can scroll to the end of the import page and to the buttons of a long dialog.

**Sign-in and terminal.** The sign-in page now tells you when a rule of your company blocks Kiro. After a new sign-in with Google or GitHub through the browser, signing out now also asks Kiro to end that session. `kirocrew stop` now also works after you paused Kiro Crew with Ctrl+Z.

## [0.18.0] - 2026-12-31

This release is about speed: in our tests, chats appeared 1 to 2 seconds after an everyday start of the desktop app. In separate tests, shorter instructions to the model cut the credits for a Kiro Agent task by about 11% on average across 23 models. The agent can now also work on other parts of your request while a slow command runs or waits for your approval.

### Your chats appear in about 2 seconds

On an everyday start, you now see your chats and can type much sooner. In our tests with 2,500 saved chats, this took 2 seconds on Windows, down from 24. On Linux it took 2 seconds, down from 12, and on a Mac 1 second, down from 8.5.

Your update from 0.17 to 0.18 still takes longer, about 53 seconds in our Windows test. For later updates, the restart takes about 6 seconds instead of 128 on Windows and about 5 instead of 59 on a Mac. The first start after an update can take about 7 seconds on a Mac.

### The agent works while a slow step runs

While a test, a deploy or a review is still running, the agent can now do the parts of your request that do not need its result. It can also start slow commands that do not depend on each other at the same time. If you want it to wait, tell it so in the chat.

- **More work during the wait**: with Auto, the default, the agent did other work during the wait in 67% of our test chats, up from 53%. With Claude Opus 5.5 the share rose from 69% to 97%, and with Claude Sonnet 5.6 from 54% to 97%.
- **Earlier results**: with Claude Sonnet 5.6, a task that repaired five packages took 135 seconds instead of 191. In a deploy task, the first part of the report was ready after 15 seconds instead of 4 minutes, but the whole task took about as long as before.
- **What work during a wait costs**: in our tests, a task used 2% to 8% more credits on average for this extra work, depending on the model.

### Shorter instructions, fewer credits or tokens

Kiro Crew gives the model its own instructions together with your request, and these are now shorter. This works by itself in every chat.

- **With Kiro Agent**: in our tests on 23 models, a task used about 11% fewer credits on average. With Auto, the default, it used about 3% fewer. The agent completed 95% of the tasks, up from 91%.
- **With Claude Code**: in our tests on 10 models, a task used about 10% fewer input tokens (pieces of text the model reads) on average, but two models used more. The agent completed 98% of the tasks, up from 93%.

### Skills open with fewer tries

When a task needs one of the skills under Customize > Skills, Kiro Agent now needs fewer tries to open it. In our test, it made 1.3 tool calls on average to open a skill, down from 2.3. In 64 chats for each version, calls that failed because the agent used a skill's file location instead of its name fell from 31 to 1.

### The agent keeps working while you decide

When the agent asks for your approval in a dashboard chat and you do not answer within 30 seconds, it can now usually go on with other work. The request then stays open, and the agent can try that step again when you approve it later. Some approval requests from helper agents (sub-agents) expire after 10 minutes by default.

To make the agent wait two minutes for you in dashboard, Slack and Discord chats, run `kirocrew config set agent.tool_approval_timeout_secs 120` in a terminal on the Kiro Crew computer.

### Ask the agent to come back later

In a chat, ask "remind me here in 20 minutes" or "check this again here tomorrow at 9 am". At that time, or as soon as the chat is free, the agent continues in the same chat and still knows what you talked about. If you closed the chat, you get a notification, and the agent waits until you open it again.

In conductor mode, where one chat hands work to other chats, the agent can set, list and cancel these check-ins without asking for your approval.

### Fewer pauses in long chats

Kiro Crew can now summarize the older messages of a long Kiro Agent chat in the dashboard while you keep working, but not in scheduled, Incognito or Temporary chats. The model must be able to read at least 400,000 tokens (pieces of text) at once, and Auto-Compact Threshold must be 50% or more. This is on by default and uses credits, and you can switch off Compact long chats in the background under Settings > Chat > Advanced.

### Long commands in Bot chats, and a 2-hour limit for background commands

Kiro Agent can now run a long command, such as a test, in the background in a Bot chat. It can also do this in a chat the Bot opens for longer work if the Shared Crew preview is off. For that separate chat, choose Trust both in the Bot's Profile > Settings > Permissions and in the chat's approval menu.

In every chat, once a Kiro Agent command has run in the background for 2 hours while the computer is awake, Kiro Crew asks it to stop and posts a notice in the chat. This limit is fixed. To run a longer command yourself, open Terminal in the chat's side panel.

### Answer requests from the bell

Turn on Smart notification, which is off by default, under Settings > Notifications > Sources, and the dashboard alerts you only when something needs you, such as an approval or a question. Press the bell to answer most of these. The bell then leaves out most failures, so look for failed jobs on the Schedule page and for failed tasks on the Task Runner page (add it to the left side under Settings > Display > Sidebar).

### In the chat

- **Write during a long command**: when you send a message with Steer, Kiro Agent can now move the running command to the background and read your message sooner. In our test, the answer to the new message came after 3 seconds instead of 42. To stop this, switch off Move long commands to the background automatically under Settings > Chat > Advanced, then start or resume a chat.
- **After your own command**: in a regular local chat in the main dashboard window, type `!`, a space and a command, choose Review terminal command and confirm the run. If Kiro Crew runs on a Mac or Linux, the agent can now go on by itself once the command has ended and the chat is free. In zsh, the usual shell on a Mac, you may still need to send a message after a loop, `source` or a command with `$(...)`.
- **Short waits**: in a regular dashboard chat, Kiro Agent now tries to run a short wait in the background, so it can answer your message sooner. In conductor mode, if you write while the agent waits, it now answers you first and still does the next step on time.

### Get your settings back

Kiro Crew now keeps earlier versions of its main settings, including how your Bots are set up, but not their chats. If an edit goes wrong, run `kirocrew config restore` in your own terminal on the Kiro Crew computer and choose the version to go back to. The restored settings can also contain old passwords, keys and tokens, so enter again any that you changed since then.

### Connect other services

- **Sign in to a service**: under Settings > Connections & MCP > Connections, press Connect on a service. Kiro Crew opens the sign-in page or shows you the steps.
- **GitHub with a token**: under Settings > Connections & MCP > Connections, on the GitHub card, press Use an access token if you see it, or else press Connect. Follow the link to get a personal access token from GitHub, paste it and press Connect. You no longer have to register an app with GitHub.
- **More tools for your agent**: under Settings > Connections & MCP > MCP Servers, press Add. Choose Find a server, search the public catalogs and press Add on the one you want, or choose Add your own. You may have to restart open chats.

### Start work from a script or a change

- **From your script**: under Settings > Webhooks, press New connection, enter a name, choose a chat or a Bot, and press Create. Save the token now, because you see it only once. Then press Copy example to get code that a script on the Kiro Crew computer can use to send messages to that chat or Bot.
- **From a change**: for GitHub, first install `gh` on the Kiro Crew computer and run `gh auth login`, for a public repository too. For GitLab, install `glab` there and run `glab auth login`. Then, under Settings > Webhooks, press New watch, choose GitHub, GitLab, a file or another source, enter the details, choose a chat or Bot, and press Create.
- **What a watch does**: the first check only notes what is already there. After that, the agent starts work when something is new or changed. The checks use no credits, but the agent's work does.

### Bots and scheduled jobs

- **Refresh a Bot's Dashboard**: a Bot can add small scripts that update its Dashboard tab without credits. Each new or changed script stays off until you turn it on in Schedule.
- **Let a Bot look for work more often**: give a Bot a goal, then turn on Heartbeat on its Schedules tab. The Bot looks for work every hour, and you can now choose every 10 minutes. Each time uses credits.

### When you reach your Kiro plan limit

When you reach a 5-hour or weekly limit, open Settings > Kiro account. You now see whether you are using bonus or add-on credits. If none are left, you may see when you can continue and a link to upgrade or buy more.

### Computer Use on a Mac

- **Apps you do not have in view**: first complete Set up Computer Use under Settings > Computer Use. The agent can now work in an app that is hidden, minimized, in full screen or on another desktop, and your pointer stays where it is. For some clicks and typing, a hidden or minimized window shows for a moment.
- **Clicks in Chrome and Slack**: the agent can now press buttons and links in these apps that did not respond before.
- **One window of many**: when an app has several windows open, tell the agent which one to use. It works in that window, even while another window of the app is in front.

### Ask Kiro Crew on a Mac (Preview)

- **A small icon**: in the Mac desktop app that runs your Kiro Crew, turn on Ask Kiro Crew under Settings > Developer > Feature Previews and complete Set up Computer Use under Settings > Computer Use. Then choose Ask Kiro Crew from the Kiro Crew icon in the menu bar. A small icon now shows below the menu bar, and the panel opens when you point at that icon.
- **Find a button**: ask "show me where to click". Ask Kiro Crew can mark the place on your screen with an arrow or a circle.
- **Ask about "this"**: select text or open a document, point at the small Ask Kiro Crew icon and ask "rewrite this" or "what is in this file?". Small labels show whether the text or the document goes with your question. Press the x on a label to leave it out.

### More from Ask Kiro Crew on a Mac (Preview)

- **Work at a set time**: in the Ask Kiro Crew panel, ask for daily or weekly work, such as "every weekday at 9, open the dashboards and write my summary in Notes". If Kiro Crew is open, your Mac is unlocked and the panel is not busy with another request then, the agent works in your apps and asks before each click and keystroke. To let it work alone, go to the Schedule page and set the job's Approval to Trust, which also covers its commands and connectors.
- **A live voice**: Amazon Nova Sonic can now listen in a voice conversation with Ask Kiro Crew, and speak the replies if Speak replies is on. During the conversation, Amazon Bedrock receives everything the microphone hears, other people included, and a minute with a lot of talk costs your AWS account about one cent. With the AWS CLI installed on your Mac, open Settings > Computer Use > Live conversation, enter the name of an AWS profile that has the `bedrock:InvokeModel` permission, choose a region and press Confirm and enable.

### Comments, Focus Mode and remote chats

- **Send comments from the keyboard**: add your comments to a file or an artifact. Then press Command+Enter on a Mac, or Ctrl+Enter elsewhere, to send them all to the chat.
- **More room on a computer**: turn on Start in Focus Mode under Settings > General. The next time you open Kiro Crew, the top bar and the left buttons are hidden. Point at the top or left edge to see them.
- **Remote chats without a connection**: if another Crew that you opened inside your dashboard loses its connection, you can still read its open chat and finish your message. Send it when the connection is back.

### For people who write programs and apps

- **Your own chat program**: with the owner's sign-in, your program can now use the Crew API to write to a chat, stop its work, rename it or close it. Your program can also answer the agent's questions.
- **Other computers**: with your permission, an app can now create computers in your AWS account and delete the ones it created. If Kiro Crew runs on a Mac or Linux, you can also connect another Mac or Linux computer over SSH on the app's page.
- **Variables for MCP servers**: if a scheduled job of your app sets an environment variable, `${NAME}` in the settings of an MCP server that is not shared between chats now gets that value.

### Security

- **Scheduled jobs and tasks**: an agent in the sandbox can no longer cancel another chat's scheduled run or read its run history. It also cannot stop or inspect that chat's tasks.
- **AWS keys**: under Settings > Security, three rules that stop the agent from reading AWS keys out of environment variables now show as always on. Earlier versions also applied them when their switches showed off.
- **Group chats**: when you write to a Webex, Feishu or WhatsApp group from the dashboard, Kiro Crew no longer adds your private memories to what the agent reads for its reply.

### Notable fixes

**MCP servers.** When you add a server on the MCP Servers page, its tools now show Always allow, which means Kiro Agent can use them without asking you first. To approve a tool each time in Normal mode, open the server there and choose Ask for that tool. When you restore a backup or import a Crew, new or changed servers on that page arrive switched off, so turn on only the ones you trust.

**Company networks.** If your network needs an HTTP proxy, you can now check a public `https://` server on the MCP Servers page and use its tools in a Kiro Agent chat. On the computer running Kiro Crew, you can set the `HTTPS_PROXY` environment variable or use the proxy settings in Windows or macOS.

**Proxy addresses.** If your company's proxy needs a password, set `HTTPS_PROXY` to an address such as `http://user:password@proxy.example.com:8080`, then restart Kiro Crew and open a new chat. An address without `http://` in front, such as `proxy.example.com:8080`, now also works in Kiro Agent chats.

**Command-line sign-ins.** On a Mac or Linux, the sandbox now also hides Docker and gcloud sign-ins that you moved to another folder with `DOCKER_CONFIG` or `CLOUDSDK_CONFIG`. These tools can then look signed out to the agent. In the strict sandbox, the same can happen with `gh`, kubectl and the AWS CLI.

**Decisions (Preview).** If you use Decisions, two of its sharing switches are off again: one for the chats and pull requests a loop watches, and one for excerpts from your saved memories. Under Settings > Developer > Feature Previews, open Decisions and read what each one sends before you turn it on.

**AWS GovCloud (US).** Under Settings > Kiro account, Company SSO now accepts a Kiro profile in us-gov-west-1 or us-gov-east-1 for chat and your credit balance. You can also use Work account if that option appears in your local dashboard. If you leave AWS Region empty for Company SSO, Kiro Crew uses the Region in your GovCloud start URL, or us-gov-west-1 if that URL names none.

**Apps.** If Auto-Improvement or Dev Fleet shows Permissions waiting for approval after you install 0.18.0, open the app's page and approve only if you agree to the list. Until then, the features that need these permissions do not work. When you press Update on an app's page later, Kiro Crew first lists any new permissions that would take effect at once and asks you to approve them.

**Faster first answers.** When you reopen a chat or Bot after Kiro Crew starts, its first answer now begins sooner. In our tests it began about 1 to 3 seconds earlier.

**Chat.** When you write after midnight in a chat from the day before, the agent now knows the new date and time. If you close a busy chat, your waiting messages no longer start, and you find them there when you open it again. In our test with a very long chat (50 MB), one message now writes about 1 KB to the disk instead of 207 MB.

**Keeping your edits.** When you write a new prompt under Customize > Prompts, the browser's Back button now asks in more cases before you lose it. On the Schedule page, Cancel now asks before it drops your changes to a job. If an agent uses its artifact tool to replace text you saved on an artifact's page, you find your copy under Version, except for dashboard packages.

**Sending a message.** Text you type right after you press New no longer goes to the chat you are leaving. If you send `/compact` or `/goal` with Steer while the agent answers, it now waits in the queue and, by default, runs after the answer.

**Approval modes.** In Approve for me, Kiro Agent may refuse a delete or an upload that you ask for in the first message of a chat. If it does, ask again in your next message. A mode you pick in a Bot's chat, such as Normal or Reads, now stays on after Kiro Crew restarts or updates.

**Updates.** Once you are on 0.18.0, Restart and install now under Settings > About in the desktop app asks you first when a restart would stop running work. When Kiro Crew asks before such a restart, it now names the running chats by their titles. If the power fails soon after you run `kirocrew update` on 0.18.0 or later, Kiro Crew can now still start.

**App updates.** If the power fails while an app such as Dev Fleet updates, the app's files are no longer left empty.

**Dictation.** With Local selected under Settings > Voice, live dictation now stops the microphone if it falls too far behind, and then writes down what you already said. Before, you could lose the last 90 seconds or more. With Detect language automatically selected, it now usually keeps your language after a long pause in a quiet room, but background noise can still lead to wrong words.

**Paid AWS services.** With Transcribe (AWS) selected under Settings > Voice, live dictation no longer keeps a processor core busy. When Kiro Crew asks you to confirm a paid AWS service and your AWS sign-in ran out, it now says so and shows Retry.

**Search.** In a terminal, `kirocrew memory search 部署` can now find that word inside a Chinese sentence in your saved memory history, and Japanese words work too. In a chat's Files panel, a Content search can now find text in much longer lines.

**Switches that came back on.** A Kiro Crew tool that you switched off from a card in the chat now stays off after `kirocrew setup`. If you delete the job of a Bot's check-in on the Schedule page, a change to another check-in no longer restores the deleted job.

**Background jobs.** When several background jobs finish close together, the chat now shows the agent's replies about the later jobs too. After an update, a waiting chat can continue and tell you which jobs were running. If the agent fails to respond when a background command finishes during a scheduled run, Kiro Crew now asks the agent to continue.

**Work that was cut off.** In conductor mode, if a request limit or a server error cuts off the agent just as another chat reports to it, the agent now continues by itself. If Kiro Agent stops unexpectedly just as background jobs end, the chat now goes on and tells you the results. If Kiro Crew crashes or you stop it while background jobs run, the chat now tells you to send a message to go on.

**Helper agents.** If your own agent lists a helper whose limits keep Kiro Agent from starting it directly, your agent now gets instructions for running that helper separately.

**YOLO in one chat.** With YOLO set to Per chat under Settings > Security, turning it on in a chat now also covers the background chats its agent creates. This ends when you turn YOLO off in that chat. If you turned on a denied command rule for wiping a disk, for example, that command still asks you first.

**Approvals.** When you ask the agent to delete something in AWS, it can now run the command under your approval mode instead of refusing. Every approval card in the dashboard now warns you when the command is on Kiro Crew's list of cloud commands that cannot be undone. If a restart closes an open approval request, the chat now says so, and the agent knows that the command did not run.

**Several approvals in a row.** After you answer several approval requests one after the other, no empty box stays above the message field.

**Schedules.** If Kiro Crew restarts just before a one-time job starts, the job can now still run afterward. A run that you cancel no longer counts as a failure. If you run a one-time reminder early, it now still comes at its set time.

**Schedule history.** On the Schedule page, a run that was skipped, for example because its Bot was paused, now shows Not run instead of OK. In a job's result, sentences before and after a tool call no longer run together.

**Slack answers.** If Slack asks the connection under Settings > Messaging Channels > Slack to slow down, Kiro Crew now waits and tries again to post the answer. Before, you could miss it. It now does the same with a request for your approval.

**A Bot's scheduled results.** When a Bot's scheduled job reports its result in the Bot's chat, you no longer get a second copy as a Slack direct message. To get it in Slack too, edit the job on the Schedule page, enter the Slack channel's ID in Channel ID, and keep Silent mode off.

**Talk to Ask Kiro Crew.** In a voice conversation with Ask Kiro Crew on a Mac, you can usually leave out "Kiro" if you start speaking within 8 seconds after listening starts. The same applies to your next sentence if you start it within 8 seconds after Kiro Crew finishes speaking. Words you say to someone else in either of these moments may also reach the agent.

**Task Runner.** When Task Runner creates a separate working folder for a git repository, it now tells each step to use that folder. In that folder, Task Runner runs one step at a time to keep each step's changes after it passes, so the run can take longer. If a step switches that folder to another branch, Task Runner stops and tells you where to find the work.

**Failed Task Runner runs.** When a Task Runner run fails, its page now shows the reason. When the agent starts a run, it now names the folder the run is for, and in a git repository you usually find the result on a new branch. If two chats run task files with the same name, the second run no longer stays at running forever.

**Running a task file again.** If a chat, a schedule or `kirocrew run` starts a task file again after it finished or after you changed it, all its steps now run.

**Results in Task Runner.** When a step's own report says that the step failed, Task Runner now usually marks it as failed instead of done. When the agent starts a run, it now points you to the Task Runner page to see how the run ends, because the chat gets no message about it.

**Changes to an MCP server.** If a chat loses access to a custom server after you edit it under Settings > Connections & MCP > MCP Servers, start a new chat to use the updated settings. An open chat no longer starts the server with new arguments and missing environment settings.

**Pause all.** In conductor mode, if Kiro Crew restarts while the crew is paused, Resume all now skips any turn you stopped yourself. If you stop a worker on this computer yourself, the conductor is now reminded to ask you before it gives that work out again, even after Pause all or a restart. Pause all now also stops commands that run in the background, and Resume all continues the chats that Pause all stopped.

**Memory in other languages.** With SQLite 3.54 or later, Kiro Crew could stop responding while it saved a memory that contains Chinese characters or accented letters. One user reported that this happened 20 to 30 minutes after startup. The freeze is fixed.

**Saved facts.** If you change a saved fact in one chat, Kiro Crew now usually keeps the new value when it later saves what it learned from an older chat.

**Desktop app on Windows.** The app now opens again by itself if it installs an update when you quit, its window no longer grows a little at each restart, and it no longer hangs on the loading screen after an update.

**Desktop app on a Mac.** The background service now starts the updated version. If you still get the old version, run `kirocrew service install` once in a terminal. If the app in Applications says that it will not update itself, press Restart from Applications, and the app now stays there.

**Commands on Windows.** For text of more than one line, use `kirocrew.exe`, which now comes with the desktop app. It passes on every line and every option after the text. If you or your agent run `kirocrew.cmd` instead, everything after the first line is still lost.

**Linux packages.** If you installed the desktop app from a deb or rpm file and it restarted itself for an earlier update, quit it and open it once from the applications menu. You can then install updates as usual. An rpm update also now keeps the `kirocrew-desktop` command.

## [0.17.1] - 2026-12-28

You can now sign in to Kiro Crew with a Kiro profile in AWS GovCloud (US). This hot patch for 0.17.0 also fixes a retry issue in Bots that run on Claude Code.

### Notable fixes

**AWS GovCloud (US).** Under Settings > Kiro account, Company SSO and Work account now accept a Kiro profile in either us-gov-west-1 or us-gov-east-1 instead of stopping at "Kiro refused to list your profiles". Chat and your credit balance work with that sign-in too. With Company SSO you can leave AWS Region empty, and Kiro Crew takes the GovCloud Region from your start URL.

**Bots on Claude Code.** If a request fails before Claude answers, the Bot no longer resends its background information on the next try. Repeated failures, such as those caused by an expired Claude sign-in, no longer fill the chat's history with copies of that information.

## [0.17.0] - 2026-12-17

In Kiro Crew 0.17.0, Kiro Agent runs only on Kiro Crew's own engine, and a new approval card shows the whole command. Settings > Display > Theme adds two holiday themes, Kiro Christmas and Kiro New Year. Linux gets a built-in Computer Use driver, each chat browses in its own window, and file changes show whole at any size.

### Kiro Agent on its own engine

Kiro Crew no longer installs or uses kiro-cli, and every Kiro Agent chat runs on the engine that Kiro Crew ships. You sign in under Settings > Kiro account, or from a terminal with `kirocrew kas login`. On the same page, Use a Kiro API key saves a key, and Use this key instead of my sign-in puts that key first.

### Approvals and trust

- **New approval card**: a pending tool approval is a card above the composer with the whole command, Reject, Trust and Allow once, and Trust sets how long a grant lasts.
- **Approval modes**: the composer's picker sets Normal, Reads, Approve for me or Trust for this chat, Settings > Chat > Sessions > Default Approval Mode sets it for new chats, and YOLO is on Settings > Security.
- **Irreversible cloud commands**: in a chat you attend in Normal or Trust, a cloud CLI command that cannot be undone, such as a bucket delete, waits for you. Scheduled and other unattended runs keep their own approval policy and log the command. Settings > Security > Irreversible cloud commands lists what you always allow.

### Denied commands ship off

Built-in denied-command rules now ship off, and you turn each one on under Settings > Security > Denied Commands. Rules your organization pins and rules you added yourself still apply. A recursive force delete of the root or home directory itself is always refused.

### Ask Kiro Crew on a Mac (Preview)

In the Mac desktop app, turn on Ask Kiro Crew under Settings > Developer > Feature previews, and the shortcut on its card under Settings > Computer Use, or the menu bar, opens a panel over any app. Type a request or talk hands-free, and Kiro Crew does it in your Mac's apps, with Stop and Pause, in one desktop chat in History. It needs Computer Use on, and it sends no screenshots unless you turn on the card's screenshots switch.

### Computer use

- **Built-in Linux driver**: on Linux, Computer Use runs Kiro Crew's own driver on X11 and Wayland with no download, and `"driver": "upstream"` in `computer_use.json` still selects the open-source driver.
- **Headless Linux**: a Linux gateway with no desktop session can start a private desktop from the Computer Use setup on Settings > Computer Use.
- **Watch and stay awake**: under Settings > Computer Use, Live view of the agent's window shows that window in a chat card, and Keep the screen awake while Computer Use runs keeps the screen on, both off by default.

### The agent's browser

- **A window per chat**: each chat browses in its own browser window, so one slow page no longer holds up other chats, and `browser.windows.max_open` and `browser.windows.idle_minutes` cap the open windows and close idle ones.
- **Copy the address**: the browser's live view can copy the current page address.

### Chat

- **Mark a reply unread**: an agent reply's menu has Mark unread from here, and when you come back to the chat it opens at that reply.
- **Where you left off**: with Session summaries on under Settings > Chat > Sessions, a chat you return to after 30 minutes or more ends with a Where you left off line taken from its session summary.
- **Search**: Search this chat marks its matches in the transcript and gives each result Show in chat, and a right-click on selected message text offers Search with Google.

### Media and file changes

- **Play sent media**: a video or audio file you send in a chat plays in the message.
- **Whole file diffs**: the file viewer shows a file's changes whole at any size, and it compares notebooks, CSV, spreadsheets, PDF, Office files and archives.
- **Hide the tasks bar**: Hide the background tasks bar hides the bar above the composer until a new task starts or a task needs you.

### Sessions and sidebar

- **Undo a close**: closing a session shows Session closed. with an Undo button.
- **Sort by unread**: the session list's sort has Unread, then newest, and a new chat made in a colored folder takes the folder's color.
- **New chats in a tab**: with Settings > Chat > Open Sessions in Their Own Tab on, a new chat opens in its own tab instead of replacing the active one.

### Files in chat

- **Any file type**: chat and Files panel uploads accept any file type, including files with no extension such as Makefile.
- **Office files in the browser**: the file panel draws .xlsx and .docx files, and .pptx and .ppt slides, in the browser, with no LibreOffice on the host.
- **Larger HTML artifacts**: HTML artifacts up to 25 MiB open in the viewer.

### Terminal, editor and battery

- **Run in terminal results**: Run in terminal, from a shell block, a run-it-yourself card or a `!` command, sends the command's exit code and last output lines to the chat.
- **Open in Kiro IDE**: in the desktop app, a file path's menu and the side panel's file menu offer Open in Kiro IDE.
- **Host battery**: the desktop metrics card shows a BAT row, and `power.low_battery_pct` (off by default) sends a note when the host runs on battery at or below that level.

### Automations (Preview)

Turn on Automations tab under Settings > Developer > Feature previews, and Customize gets an Automations tab. It lists, read-only, everything that starts work on its own, such as schedules, Bot check-ins, loops, monitors and webhooks, with a link to the page that controls each one.

### Background tasks

A chat's background tasks show in a Background tasks list in the composer dock and the side panel, with Stop on each task and Stop all tasks. A long tool call in a personal Kiro Agent chat moves to a background job and the chat replies when the job ends, while Bot chats keep their tool calls in the foreground. The Auto background switch is under Settings > Chat > Advanced.

### Usage

- **What each model delivered**: `kirocrew usage models` prints each model's sub-agent runs, the runs that ended clean, the credits per clean run and the median run time, and `--by-effort`, `--by-kind` and `--by-tier` split the rows.
- **Defaults per kind of work**: the `subagent_coding`, `subagent_research`, `subagent_writing` and `subagent_review` roles in `agent.role_models` and `agent.role_efforts` set the model and effort for each kind of sub-agent. All are empty by default.
- **Usage limits**: when your Kiro plan has usage windows, the credit pill shows each window, and agent work that reaches a spent window waits until that window resets.

### Slack

- **Roles for shared people**: under Settings > Channels > Slack > Share Slack access, each person has a name and a Guest or Member role, and members can use memory look-up.
- **Change a role from Slack**: ask in your own Slack message to change a person's role, and Kiro Crew saves the change only when you press its card.
- **Relay mode**: with `slack.transport` set to `relay`, a team Crew takes Slack events and answers through the Kiro relay and holds no Slack token.

### Bots

- **Starred Bots first**: starred Bots stay at the top of the Bots roster, and you can drag them or move them with Alt+Arrow Up and Alt+Arrow Down.
- **Keep the roster open**: Settings > Display > Sidebar has Keep the roster open on the Bots page, off by default.
- **Out-of-date Dashboard fields**: a Bot's Dashboard tab marks the fields that are out of date, and Kiro Crew wakes the Bot to write them again. `kirocrew cron pause` on the wake job stops the wakes.
- **A Bot's own Slack app (Preview)**: with Give each bot its own Slack app and full Slack tools on under Settings > Developer > Feature previews, a Bot's profile card connects it to Slack.

### Bot messaging (Preview)

Turn on Bot messaging under Settings > Developer > Feature previews, then restart Kiro Crew. The Bot list then has a Channels section, where you make channels and DMs for you and your Bots. A Bot with its own Slack app picks its Slack channels in the Channels group on its Profile tab.

### Sub-agents

- **Credit budget**: a sub-agent run has no turn or time limit by default, and `agent.subagent_max_credits` (5000) stops a run that spends too much.
- **Health notices**: the parent chat gets a notice when a sub-agent stalls or runs longer than one hour.
- **Tool calls on the card**: a sub-agent card's Tool calls row names each call and opens to show its input, result and duration.

### Schedules

- **Approval mode per job**: a job's Approval field on the Schedule page offers Normal, Reads and Trust, and `kirocrew cron add` takes `--approval-mode`.
- **Goals without a card**: with `goal` or `key_results` in `agents.<name>.self_apply`, a Bot changes its own goals or key results without a card.
- **More jobs at once**: `cron.max_workers` sets how many script and command jobs run at the same time, 4 by default.

### Memory

- **Pinned memory on**: Pinned memory under Settings > Memory is on by default, so the agent can pin a memory for the whole chat.
- **Graphs**: the memory graph opens full screen over the page, and the knowledge library's entity graph is drawn the same way.
- **Knowledge for one Bot**: when you add a knowledge source, Available to sets it for every Bot or for one Bot only.

### Settings and devices

- **Update overnight off**: Update overnight under Settings > About is off by default, so an update waits until you restart Kiro Crew.
- **Holiday themes and a font**: Settings > Display > Theme has Kiro Christmas and Kiro New Year, each in dark and light, and Font Family has Atkinson Hyperlegible.
- **Ctrl on a touch screen**: the touch terminal's key bar has a ctrl key that sends the next character as a control code.

### Harnesses

- **Kiro Workflows on Kiro Agent**: with `agent.kas_workflows` on (off by default), a Kiro Agent chat runs Kiro Agent's own workflows, and Kiro Crew holds each step's questions and approvals for you.
- **Strands providers**: Settings > Agent Harness > Strands has Your providers, with presets, a model picker and Test connection, and a Python environment button that sets up or upgrades Strands in one click.
- **One Claude Code built-in off**: an agent's `excludedTools` entry `@builtin/<Name>` turns off one Claude Code built-in tool.

### Connections and MCP servers

- **Connect from the chat**: when a task needs a service, the chat offers a Connect card, or a Set up card for a service such as GitHub that needs your own OAuth app.
- **Reconnect**: when a service sign-in stops working during a call, the chat shows the Connect card with Reconnect.
- **OAuth client secret**: a remote MCP server whose oauth block names a `clientId` has a Client secret field on its MCP Servers row, kept in Kiro Crew's encrypted sign-in vault instead of `mcp.json`.

### Channels

- **Telegram as a Bot**: send /bots in a Telegram DM or forum topic to run it as one of your Bots.
- **Discord owner**: `discord.owner_id` names the Discord owner, and only that person approves tool calls and gets grants.

### Artifacts and the browser card

- **Unpublish**: the artifact Publish panel shows where you published the artifact and has Unpublish.
- **Page address**: a finished browser card has Copy URL and Open in new tab.

### Canvas

On the Artifacts page's canvas, the toolbar has a Pen tool for freehand strokes, and a shape's text can sit at the top as a label for a container.

### Command line

- **Traces**: `kirocrew trace list` lists recent traces, newest first, with `--limit` and `--json`.
- **Detached runs**: `kirocrew chat --headless --detach` starts a run that the gateway keeps after the command exits.
- **Jobs and grants**: `kirocrew cron list --json` shows each job's last run and result, `--every` takes a unit such as `1h`, and `kirocrew grants` lists, approves, pauses and revokes the grants apps hold.

### Turkish

The dashboard is available in Turkish under Settings > General, and Turkish is also a reply language choice.

### Faster dashboard

- **Long chats**: long chats scroll and redraw with less work, and the dashboard skips code blocks and tables off the screen while you scroll.
- **First load**: the first screen loads less code, and a Bot's Dashboard tab reads its page sooner.
- **Less memory**: each chat's helper MCP servers hold about 31 MB less, and each KAS engine about 18 MB less.

### Crew API for local apps

- **Follow a chat**: the owner can follow a dashboard chat's running turn, its items and its event stream through the Crew API, and answer tool approvals from an embedded page.
- **Wake a Bot**: `POST /v1/crew/bots/{bot_id}/wake` wakes a Bot, with `Idempotency-Key` and rate-limit headers.
- **More routes**: an allowed app can search knowledge with `POST /v1/crew/knowledge/search`, start and read workflow runs under `/v1/crew/workflows/runs`, upload a file with `POST /v1/files` and send a bell notification with `POST /v1/crew/notifications`.

### For app builders

- **Apps that chat with Bots (Preview)**: with Let installed Apps chat with your Bots on under Settings > Developer > Feature previews, an installed app gets its own Crew API grant.
- **Pull requests from apps**: `ctx.source` reads a pull request and its checks, and an app can open and advance its own pull requests through `gh`.
- **Manifest and servers**: an `app.json` cron entry takes `alert_after_failures`, and an app's MCP servers get `KIROCREW_APP_NAME` and `KIROCREW_APP_DATA_DIR`.

### For organizations

- **Bot export and import**: `capabilities.bot_share` lets an organization turn off Bot export and import.
- **Lowest deny-rule stop**: `deny_rule_min_stop` in a security policy sets the lowest stop for a deny rule, and Settings > Security shows a lock line.
- **Plugins with hooks**: Kiro Crew refuses an agent plugin that declares hooks.

### Packages for app builders

- **React**: `@aws/kiro-crew-ui` gives React hooks and five components for apps on the Crew API.
- **Rust**: the `kiro-crew` crate is a Rust client for the Crew API.
- **Unattended tools**: an installed app can run the tools you approved for it when nobody watches.

### Notable fixes

**Chat.** The text you read holds still when older messages load, and a phone's pending reads are sent again after it reconnects. A link that fills in a prompt now asks you before it sends the prompt, and the popup that offered closed chats while you typed in a new chat is gone. Hebrew text renders correctly, and an iOS chat stays still while the keyboard opens and closes.

**Approvals.** Tool approvals and the chat permission prompt show hidden characters in a command, so you read the text the tool gets. Hand-edited deny rules apply to agent tool calls without a restart, and a custom denied-command rule checks the whole command.

**Schedules.** A one-shot job runs once, a job's deadline counts only the time the computer is awake, and a job for an agent that does not exist is refused. The Schedule page shows changes made with the CLI, and its week grid shows jobs set with weekday names. You are told when a run never gets a cron worker.

**Windows.** A project on a mapped network drive gets its context, steering, skills, hooks, MCP servers and agents, and Kiro Crew asks before it reads an unfamiliar network share. HTTPS calls trust the Windows certificate store, the installer fixes a broken install in place, and update and SSH runs open no console window.

**Channels.** Slack and Telegram use the system proxy, and a large attachment finishes downloading on a slow link. WhatsApp pairing shows a QR code again, a Teams or Webex message sent while the chat compacts is queued, and Telegram runs a command typed after the bot's own @handle.

**MCP servers.** An MCP server change reaches new and open sessions, and every Always allow grant can be turned off on the MCP Servers page. Servers added with `claude mcp add` are imported, and a GitHub connection asks for repository access, so listing issues works.

**Memory.** `memory_recall` finds the right facts for a short question such as "where were we?", and memory search finds a word that follows a line break. Korean and Hindi words count whole when lessons are matched.

**Security.** Bell notes from Incognito and Temporary chats stay out of exports and snapshots, and every third-party MCP backend starts without the gateway's credentials, also on Windows. Claude Code's Bash runs inside Kiro Crew's Linux sandbox, and Kiro Crew asks once per folder before Claude Code loads that folder's `.claude` settings.

**Harnesses.** A KAS chat no longer adds a picture it already sent to every later turn, which had made long chats fail. A Claude Code chat pinned to a 1M model starts on that model, and Codex starts when a session server and a `config.toml` entry share a name. Time the computer spends asleep no longer counts toward a turn's wait limits.

**Saved state.** Saved settings, a dashboard logout, and revoked approvals, app grants and consents stay in effect after a power loss. The memory guard now catches a tool process whose memory grows fast, before the host stalls.

**Sending.** A message that did not send keeps its bubble after a refresh or a chat switch. An unsent draft stays when a chat opens in split view. Two streamed replies no longer freeze or show a directive marker.

**Updates.** An update command that ends with no error no longer waits for a process it left running. The macOS desktop app shows each update stage and tries again when an install did not land.

**Slack.** Slack v2 no longer floods reconnects and backfills, and a backfill gets past a read that times out. The Slack reconnect no longer locks up on the config file.

**Credentials.** Kiro Crew masks credentials set as PowerShell environment variables. It also masks cookies and command line credentials written in full-width characters.

**Usage.** A user on a shared credit pool sees their own credits, the organization pool and their add-on packs. Kiro Crew now records the usage of reply-thread and side chat turns.

**Desktop app.** A maximized main window reopens maximized, the system folder picker starts in the current folder, and the pet stays on screen at any dashboard zoom. The macOS app no longer installs a second Ask Kiro Crew app. The app starts a stopped gateway again at once and keeps a slow gateway that is still working.

## [0.16.1] - 2026-12-18

In this hot patch for 0.16.0, remote MCP servers that need an OAuth sign-in connect again on the KAS engine with kiro-cli 3.10 and later. Two small safety fixes for the Git panel and the browser come with it.

### Notable fixes

- **MCP sign-in on KAS**: remote MCP servers that need an OAuth sign-in sign in and connect again on the KAS engine with kiro-cli 3.10 and later, and a sign-in saved before the update is still found.
- **Git panel**: the Git panel refuses a repository whose submodule declares its own content filter, as it already refused one declared in the top repository.
- **Browser**: when the gateway cannot look up a host name, the browser tool's `http_get` no longer opens a loopback, unspecified, IPv4 link-local or cloud metadata address.

## [0.16.0] - 2026-12-10

In Kiro Crew 0.16.0, Do not disturb silences sounds and banners for as long as you choose, and on newer KAS engines Approve for me lets KAS approve routine actions. You can also search one chat folder, sign in to Kiro with a work account, see why an MCP server failed, and open the memory graph at once.

### Bots

- **Refresh a Bot's page**: a Bot's Dashboard tab has a Refresh button beside Download that asks the Bot to update its page, and a line above the page says when the Bot last wrote a value.
- **Watch a worker browse**: on a Bot's page, a Sessions row whose worker is browsing offers Live, which opens that browser in the side panel's Preview tab.

### Do not disturb

- **Do not disturb**: Settings > Notifications has a Do not disturb choice of 1 hour, 2 hours, until 8:00 or until turned off, which silences sounds, banners and push while notes wait in the bell under Show muted.
- **Quiet Bot chats**: under Settings > Notifications > Desktop alerts, Silence chats opened by Bots and scheduled jobs (off by default) mutes the sound and desktop toast of their routine turn ends.
- **Update reminders**: turn off Remind me about updates on Settings > About (`dashboard.update_reminders`, on by default) to hide the update popup, the desktop notice and the top bar's update button.

### Let KAS approve routine actions

On KAS engine 0.66.127 and later, the chat's approval mode picker offers Approve for me. KAS then approves routine actions itself and asks you when it is unsure.

### Sign in with a work account

The Kiro sign-in screen offers Work account, which signs you in with your work email through Okta, Entra ID or another identity provider. It shows only where a loopback sign-in can land.

### Find chats

- **Search one folder**: a folder's menu in the sidebar has Search in this folder, which limits session search to that folder and its subfolders and shows a removable In: chip under the search box.
- **Search past the chips**: typing in the session search box shows every match even when a tag or status chip such as Unread or Pinned is on, and the chips apply again when you clear the box.
- **Search by meaning**: with Session Search by Meaning (`session.semantic_search`, off by default) on, a result found by meaning carries a Related chip.

### Chat

- **Recall your prompts**: pressing Up in an empty composer recalls your last 20 prompts, even in a long chat whose newest rows are all agent and tool output.
- **Copy the reasoning**: an expanded reasoning block has a copy button after its toggle that copies the whole reasoning text, including what has streamed so far.
- **Times between messages**: Bot chats show the time as a centred line above a message that comes five minutes or more after the one before it, unless Show Timestamps is off.

### Keyboard shortcuts

- **Stop the reply**: Settings > Shortcuts has a Stop the reply row, unbound by default, and a chord with a modifier bound there stops the running reply in the main chat, or forces the stop on a second press.
- **Recent filter keys**: Settings > Shortcuts has three unbound rows, Recent filter: last day, last 7 days and off, that switch the session list's Recent filter.
- **Pop out a file**: right-clicking a file link in chat offers Pop out to window directly under Open in side panel.

### Settings by purpose

Settings groups its pages by purpose, with new General (language, Import / Export) and Usage (usage, WakaTime) tabs, and Display opens on Appearance. The health readout moves from Overview to About, and Memory moves under Preferences. Settings > Chat gains Refresh auto titles (`dashboard.title_refresh_enabled`, on by default), and the auto-title refresh interval is now a box you type in.

### Memory graph

- **Every memory as a dot**: the Memory page's Graph tab draws every memory as a dot at every zoom level, over a dim round for each topic.
- **Opens at once**: the Graph tab opens from the picture the browser kept, places new memories in the background, and its search gains the Words and Meaning switch the Memories list has.
- **Pan and select**: a mouse drag pans the graph, the Select an area switch draws a selection box on desktop, and one finger draws one on a touch screen.

### Memory between chats and Bots

- **Send memories to a Bot**: a chat can offer a card that sends a set of its memories to another Bot, with Send and Undo, and the receiving Bot is told only the counts.
- **Pin memories onto workers**: a chat that started worker chats can pin memories onto them with the `chat` argument of the `pinned_memory` tool, and the worker cannot unpin them.
- **Lessons from people**: `memory.lesson_origin_gate` now defaults to `enforce`, so a lesson learned from turns no person sent is saved as an on topic finding instead of a standing rule, and `off` keeps the old behaviour.

### Dreaming proposals

- **More to propose**: with `memory.dream` set to `propose` (off by default), dreaming also lists topics that many rules repeat, groups of procedure rules that could become a script or skill, and experiences no chat used for 30 days.
- **Read and label proposals**: `kirocrew memory dream list` shows the proposals, and `kirocrew memory dream label` marks each one agree or disagree.

### Canvas

- **Alignment guides**: on the Artifacts page's canvas, alignment and spacing guides show against visible shapes while you move, draw or resize a shape.
- **Shadow toggle**: on the Artifacts page's canvas, the shape toolbar has a Shadow toggle, and new shapes start with no shadow.
- **Shortcuts on show**: the canvas toolbar and its right-click menu show the text style shortcuts, and the style rows are off on a section title or a picture.

### The agent's browser

- **Private network pages**: Kiro's Chromium can load pages that fetch from private network addresses, Settings > Security > Browser turns this off with `browser.local_network_access`, and loopback and cloud metadata addresses stay blocked.
- **Trust a site for the chat**: the browser's upload approval card has a Trust choice for the site beside Allow and Deny, which also lets the agent read, click, type in and script that site for the rest of the chat.

### MCP servers

- **Why a server failed**: a failing server's row on the MCP Servers page shows when it last failed, the saved error and a fix hint for a missing command, a rejected sign-in, missing environment values or a timeout.
- **OAuth servers on KAS**: remote MCP servers set to enterprise, auto or client credentials OAuth work on newer KAS engines, and the chat says when a server needs `oauth.clientSecret` in its MCP config entry.
- **Slow starts explained**: when MCP servers time out at chat start, the message names each waiting server's place in the start queue, such as position 4 of 12, so you can judge whether a longer `agent.session_start_timeout_secs` would help.

### Harnesses and models

- **Codex plan**: a Codex chat shows Codex's own plan checklist, read only, on the task progress bar.
- **Knowledge on KAS**: choosing `kas` as the Extraction harness on the Knowledge page's Settings tab works while chats run another harness.
- **Which model answered**: when another model than the one asked for serves a sub-agent, the wave digest, the completion event and `spawn_status` say which model answered and which was asked for.

### Skill budgets

`skills.index_budget_chars` raises the startup skill index budget, and `skills.project_always_budget_chars` raises a trusted project's always-on skill budget. Customize > Skills > Context budget shows each value and where it came from.

### Channels

- **Thinking per Slack channel**: `slack.channels.<id>.show_thinking` set to true or false overrides `slack.show_thinking` for one Slack channel.
- **Dashboard link from WeChat**: a sender listed in `weixin.allowed_user_ids` can send /dashboard to the WeChat channel for a dashboard sign-in link, and `weixin.owner_user_id` names the owner whose link opens the owner's session.

### Remote and Shared Crews

- **Pin a Shared Crew**: a Shared Crew on the Kiro relay can be pinned to the Crew tab bar in the header, as SSH and SSM Crews can.
- **Remote panes over a tunnel**: with Remote Pane Relay (`instances.pane_relay`, off by default) on, a dashboard reached over an HTTPS tunnel opens a remote crew's pane through the hub.

### Command line

- **JSON from a chat**: `kirocrew chat -m` with `--json` prints one JSON result with the reply, model, usage and error, and exits 0 only when the turn succeeded.
- **Security evidence**: `kirocrew security report [--out FILE]` writes one owner-only JSON file with the policy, retention, audit chain check, denied rule counts and app trust, and changes no setting.

### App Store

The All apps list in the App Store is ordered by how much each app is used, with a few explore picks mixed in.

### Crew API for local apps

- **Conversations and turns**: a local app with its own Crew API credential can create, list, read, update and delete the conversations its own turns ran in, read back their responses, and cancel its own turns with `POST /v1/responses/{response_id}/cancel`.
- **Approvals and chats**: a local app can read its own turns' tool approvals with `GET /v1/crew/approvals` without answering them, and with the `chats:list` scope it pages through chat names with `GET /v1/crew/chats`, `after` and `limit`.
- **Owner picks the entitlements**: when a local app asks for entitlements, the owner gives only the ones they approve, and an app grant stops creating conversations once it holds 1,000 that never ran a turn.

### For app builders

- **Bots on the app's agents**: `ctx.members.create(agent=...)` makes a Bot on one of the app's own agents, and an app whose grant holds `bots:chat` can run a turn with that Bot through `/v1/responses`, with each tool call waiting for the owner.
- **Harness requirements**: `ctx.spawn.run(task, agent, require=["tools_allowlist"])` runs only on a harness that holds the agent to its tools list, with the owner's consent in `permissions.harnessRequirements`.
- **Seams and SDK helpers**: at App Kit level 66 an app registers its own provider for a core seam from its start-up context, and levels 60 to 65 add `copy_file_nofollow`, the write-side sensitive path check, the AWS CLI lookup and a running turn's thinking row in the embedded chat.

### For app builders: jobs and events

- **Job failure limit**: an app's `app.json` cron entry takes `auto_pause_after_failures`, a whole number from 0 to 10000, so a recovery job can outlast the default five failed runs.
- **Title events**: an app's session-create row can declare the `on_session_title_ready` hook and the `session_title_ready` event to learn a chat's automatic title.
- **Conversation events**: an app credential with `conversations:read` reads the event stream of its own conversations through the Crew API, as paged JSON or a live stream.

### Notable fixes

**Chat.** Session search highlights the words each result matched, and the sidebar, the project picker and the command palette find names typed with another accent form or with full-width letters. A stopped turn brings its option chips back and no longer runs again when the engine never acknowledges the Stop, a stalled turn ends with the provider's own error, and a tool call that never returned stops spinning after a reconnect. Pasting or dropping a file the window cannot attach now says so, and Quote in a message's menu puts the cursor in the composer.

**Bots and conductors.** A Bot thread cut off by a planned restart resumes by itself, and deleting a Bot closes the worker sessions its thread started. A worker that waits on CI inside its own `monitor_watch` no longer goes stale, a conductor's Dashboard tab opens its goal board without a 24 second wait, and a failed load of a Bot's goals shows Retry. A Bot's stateless scheduled job holds one pending report instead of one per run, and Bot directions written as `systemPrompt` reach its workers.

**Schedules.** Deleting a job from the Schedule page, or with `cron remove`, ends its running run, and a queued run no longer starts once its job is paused or deleted. A command job that fires every minute no longer pauses itself early, a job that paused itself after failures runs on its timer again once a manual run succeeds, and the Schedule page shows ended runs as ended after a gateway restart. A closed schedule chat opened from its link offers Resume Chat instead of Session not found, and `cron list` names a job's time zone by its IANA name.

**Harnesses.** On KAS the background runtime is no longer restarted about five minutes after each start, and a cron run's session record is deleted once nothing needs it, so the engine no longer runs out of memory. A task or workflow step whose agent exits mid-turn resumes instead of starting over with its side effects repeated, and `/effort` or another change sent long after a Stop works again. On OpenCode the model picker fills after a refused start, `kirocrew doctor` flags an OpenCode 2.x install, and OpenCode, MiMo Code and notebook edits show a file change card.

**MCP servers.** The MCP gateway sizes its process limit from the computer's memory, so about 25 servers across three chats are no longer refused, and a relayed server nobody calls stays near 30 MB instead of up to 84 MB. A failed MCP reload on KAS no longer makes every later turn fail, a KAS chat keeps its servers running when an MCP change leaves its set the same, and sign-in works with servers that need `client_id` beside basic auth. A Test or Retry result on a server row stays visible after a Probe MCP servers round.

**Memory.** Session start stays fast on stores with thousands of rules, and memory search finds memories in stores you had not opened when the embedding model changed. The Embedding Model card offers Retry after a failed download, an open memory's History lists an agent's new edit, and memory titles and recalls split sentences at Hindi, Bengali, Arabic, Urdu, Chinese and Japanese marks. The Graph tab says when its build failed instead of building forever.

**Security.** A hand-written auto-approve pattern for a shell call approves only the commands it names, and on Windows a command grant asks before it covers a second statement in the same command. In a Shared Crew only the owner can start a Kiro sign-in, switch the account or sign it out, channels refuse tool calls from a non-owner even with auto-approve armed, and a WeChat or WeCom sender admitted only by an open policy is treated as a guest. An unsupported proxy scheme such as SOCKS now fails closed instead of connecting directly, the browser card hides a password shown in a page title, and the sandbox masks secret files in the data home, including ones created later.

**Channels.** Channel messages and thread replies keep their single line breaks, an error that ends a channel turn after streamed text is named, and Discord, Webex and WeCom reconnect after a dropped connection. A Slack turn with no text posts the empty-turn notice, Slack `!title` renames the open dashboard tab, and the WhatsApp and Teams answer to a folded follow-up arrives as a new message you are notified of. Telegram refuses a file over the 20 MB Bot API limit with a note naming its size and the limit, and answers a question sent right after an album once the photos arrive.

**Windows.** Remote Crew SSH connections work when the program path in the proxy command holds spaces, git worktrees and task runs check out deep paths, and `install.ps1` no longer stops on pip's messages in PowerShell 5.1. Kiro Crew finds the AWS CLI in its Windows install folder, and a timed-out AWS call ends its whole process tree.

**Tasks and workflows.** A task or workflow step whose context overflows mid-stream ends its compaction within a time limit instead of running for hours, and a workflow step cut at the tool-call cap fails instead of passing. A Task Runner step that pauses its run no longer shows as failed, a retry from a step sends the whole run summary, and task isolation works when a task id holds spaces.

**Pages and settings.** An open artifact page reads its content, versions and comments again after a reconnect, and the Secrets and Session Environments panels ask before they drop an unsaved draft. A failed save says why when `config.json` does not parse, the dashboard shows itself offline within a second of a gateway stop, and small text on the Schedule, Customize, Deploy and Settings pages meets contrast. Screen readers name the Settings and Customize rails as landmarks and no longer call the Skills and Steering rows a listbox.

**Command line and updates.** `kirocrew doctor` reads the gateway and Discord rows correctly behind `http_proxy` and reports an embedding model the loader refuses, with its reason and fix. `kirocrew config set` refuses a number or time zone that Settings refuses and exits 1, and `kirocrew restart` without a service starts the gateway from the tree an update made current. On Settings > About a failed Linux package update shows the install command, and a numbered build links its release notes to the matching tag.

**Usage and memory use.** The Usage page counts KAS sessions and resumed sub-agents, and bills each sub-agent or workflow step to the model that ran it. Idle sessions hold less memory, and the gateway drops a chat's parsed history after a while instead of holding about 100 MB. The daily feature count `kirocrew.feature.used` goes to the built-in Kiro destination and to any `otlp_endpoints` entry that allows it, and stays off when usage data is off.

**Desktop app and Remote Crew.** The desktop app warns before it restarts a gateway that is running work, the whole top bar drags the window on Linux, and the text size you picked stays after a theme change. One Stop in a remote crew's chat window sends one soft stop, a connected crew's chat window catches up after its live feed reopens, and your own Crews no longer show under Shared with me.

## [0.15.0] - 2026-11-30

In Kiro Crew 0.15.0, Bot chats work again on Kiro CLI, the Codex, OpenCode and GitHub Copilot CLI harnesses run on native Windows, and the agent's browser finishes signing in on sites where it used to stop. Once a dashboard chat turn has run for a minute, the Running for chip above the composer shows its elapsed time and offers Notify me when done if the turn-done notification is off. You can also pin memories to a chat, draw free lines on the canvas, browse every memory on the memory graph, pause a Bot and see what each Bot spends.

### Watch a turn

Once a dashboard chat turn has run past a minute, a Running for chip above the composer shows how long it has run on the gateway's clock. If the turn-done notification is off, the chip offers Notify me when done. Choose Don't offer again to hide that offer on this device.

### Codex, OpenCode and Copilot CLI on Windows

On native Windows you can now start the OpenAI Codex, OpenCode or GitHub Copilot CLI harness by choosing it in `agent.acp_backend`, as long as `agent.sandbox` is not off. The harness then cannot read your credential files or write outside the project and its working folders. The agent pickers say when an agent does not run on native Windows and what to do instead, such as running Kiro Crew under WSL, and first-run setup also lets you choose these three harnesses.

### Pin memories to a chat (Preview)

- **Pin a memory**: turn on Pinned memory (off by default) in the Settings tab of Settings > Memory and ask the agent in a chat to pin memories you already have, and the agent is also reminded to pin what matters as its context fills.
- **Read the pins**: with Pinned memory on, a chat's side panel gains a Pinned memory item that shows the full text of every pin, newest first, and a pin's line in the chat opens that item at the pin.
- **Keep memories through compaction**: with Pinned memory on, the chat gets the current text of every pin again after each compaction, and a rule the agent saves when you correct it is pinned for the rest of that chat, with the pin shown in place of the Lesson saved row.

### Leave Claude's auto mode

On Claude Code, the model picker shows an Auto mode switch while a chat runs in auto mode. Turning it off moves the session to the default mode between replies, so tool calls come to you for approval again, and it stays off until the session restarts.

### Hooks for one Bot or folder

- **Runs in**: on the Hooks tab of the Capabilities page, a hook's Runs in picker limits it to one Bot, with its chat, tasks and sub-agents, or to chats working in one folder, and each limited hook's row names its Bot or folder.
- **Review a proposed hook**: when an agent proposes a hook to check its tool calls, a card in the chat shows the whole command and lets you tick where the hook runs before you press Create, and Undo removes the hook again.
- **Hooks folder is read-only to agents**: an agent and the programs it starts can no longer add, edit or delete hooks in the hooks folder of your Kiro home, so a hook script that writes its own log or state file there must write it elsewhere.

### Ergo 1.0

When your Kiro backend offers Ergo 1.0, the model picker lists it as Ergo 1.0 (1M context), with the reasoning effort control and a context meter sized to its 1M-token window. Kiro Crew sends it no pictures, because it reads text only.

### Tips and questions

- **Thinking tip**: with Feature Tips on in Settings > Chat, a turn that has run 3 seconds shows one exploratory tip beside Thinking, labeled Tip: with its commands drawn as keycaps, in English only.
- **Answer a question**: Enter in a text field of a tool's question card submits the card as its Submit button does, and an answer you typed there and have not sent stays when the card redraws.

### Free lines on the canvas

- **Draw a line or arrow**: on the Artifacts page's canvas, the Connector tool (L) now starts a line or arrow from any point.
- **Place an end**: on the Artifacts page's canvas, an end dropped on a shape attaches to it, and an end dropped on empty canvas stays free and snaps to the grid unless you hold Ctrl.
- **Move and label a line**: on the Artifacts page's canvas, drag a line with both ends free to move it; to label any line, double-click it, or select it and either press Enter or choose Line label in its toolbar.

### Pictures on the canvas

On the Artifacts page's canvas, drop or paste a PNG, JPEG, WebP or GIF picture up to 10 MiB, or choose Add image in the dock. You can move, resize, connect or describe the picture like a shape. Hold Shift to draw a square, or to keep a shape's proportions while you drag a corner handle.

### Canvas styles

- **Bold, strikethrough and defaults**: on the Artifacts page's canvas, shapes and stickies gain Bold and Strikethrough buttons, Cmd+B, Cmd+I, Cmd+U and Cmd+Shift+X (Ctrl instead of Cmd on Windows and Linux) set bold, italic, underline and strikethrough on any box, and right-clicking a selection offers Set as default style and Reset default style, so new shapes, stickies and text boxes start in the style you chose.

### Bot usage

A Bot's Profile tab has a Credits used row, and tapping it opens a page with the Credits used card and a Usage card. The Usage card totals credits or cost, model calls, input tokens and output tokens across the Bot's own chat, the worker sessions on its tasks and the runs of its scheduled jobs, and shows when the Bot last used the model. Choose Today, 7 days or 30 days, and the card shows Not reported for any value it did not measure, while its By model list gives the credits and cost of each model the Bot used.

### Bot faces

- **Change a Bot's face**: on the Bots page, the owner can press the face on a Bot's Profile card to open Edit avatar, and Apply saves the new avatar without opening the bot editor.
- **Bot status mark**: under Settings > Display > Bots, switch Bot status mark from the default Moving dot to Colored dot for a still dot on each Bot's face, whose color and tooltip tell you whether the Bot is working, needs you, has failed or is on watch.

### Pause a Bot

- **Pause one Bot**: Pause, beside Fresh start on a Bot's Profile card, asks you to confirm, then stops its current turn and running workers and holds its Heartbeat, check-ins, own schedules and waiting messages until you press Resume.
- **Pause several**: on the Bots page, the owner can open Pause bots… or Resume bots… at the end of the line that counts your Bots to pause or resume several Bots from one dialog.
- **See it paused**: a paused Bot's row on the Bots page shows Paused, and its Usage card tells the owner when it was paused.

### Set up a Bot

- **Goal ideas from its name**: a Bot made with New bot reads the name you gave it, and when the name points at work, such as Release Watcher, its first message offers two or three goals you can pick or replace with your own.
- **Conversation starters**: the owner can set up to four Conversation starters in a Bot's Profile settings, and the Bot's empty chat shows them as buttons that send that prompt as the first message.
- **Proactive work in one place**: a Bot's Schedules tab opens with a Proactive section that holds its Heartbeat, its Check-ins card and its patrol, with a link to the Goals tab where its reports land.

### Bots

- **Memory a Bot uses**: for each memory, a Bot's `memory_list` tool shows the last time recall returned it and how many times recall has returned it.
- **Jobs from helper chats**: a scheduled job a Bot's helper chat creates now belongs to the Bot, so the Bot's own chat can list, pause, trigger and remove it and gets its results after the helper chat closes.
- **Bot schedules**: once you and a Bot both have scheduled jobs, the Schedule page lists your own jobs under Your schedules and each Bot's jobs under Bot schedules, grouped by Bot with an Open bot link.

### Crew API

- **Cancel a turn**: the machine owner can stop a running Crew API turn with `POST /v1/responses/{response_id}/cancel` and get its Response back, and a tool call of that turn still waiting for approval can no longer be approved.
- **One event stream**: the owner can call `GET /v1/crew/events` without a conversation to read the whole instance's stream of created and deleted conversations and revoked grants, with `Accept: text/event-stream` for Server-Sent Events that resume from `Last-Event-ID`; if a client's cursor predates the oldest kept event, the API tells it to read the current state and continue from `latest_seq`.
- **Pause an app**: the machine owner can pause an app's grant with `PATCH /v1/crew/owner/grants/{grant_id}` and resume it with `POST /v1/crew/owner/grants/{grant_id}/resume`, and the paused app's requests are refused with `grant_paused`.

### Crew API approvals

A Crew API client can remind someone about a waiting tool approval without polling: `GET /v1/crew/events` sends `approval.requested` when an answer is needed and `approval.decided` once it is given. The owner can list the tool approvals of Crew API turns with `GET /v1/crew/approvals`, filtered by `state` and `conversation` and paged with `after` and `limit`, and read one with `GET /v1/crew/approvals/{approval_id}`.

### Crew API: Bots and retries

The machine owner can read a Bot's goals with `GET /v1/crew/bots/{bot_id}/goals` and its reports with `GET /v1/crew/bots/{bot_id}/reports`, and an app holding `bots:read` can do the same for its own Bots. The Crew API honors an `Idempotency-Key` header on `POST /v1/responses`, on the conversation routes and on the `POST` routes for artifacts and artifact comments. Retry the same request with the same key within 24 hours to get the original result without running the work again or paying twice.

### Artifacts through the Crew API

- **Save and read**: the machine owner, or an app holding `artifacts:write`, can save artifacts with `POST /v1/crew/artifacts`, one holding `artifacts:read` can list and read them with `GET /v1/crew/artifacts` and `GET /v1/crew/artifacts/{artifact_id}`, and an app sees only the artifacts it saved.
- **Change and delete**: `PATCH` and `DELETE /v1/crew/artifacts/{artifact_id}` change and delete an artifact with `artifacts:write`, and `GET /v1/crew/artifacts/{artifact_id}/versions` lists its versions with `artifacts:read`.
- **Comments**: an app can list and add comments on its own artifacts with `GET` and `POST /v1/crew/artifacts/{artifact_id}/comments`.

### Memory

- **Memory stays current**: Settings > Memory refreshes when you come back to it and every 30 seconds while it is open, so changes made from a terminal appear without taking focus from an open draft.
- **Read another memory store**: `kirocrew memory list`, `kirocrew memory search` and `kirocrew memory stats` take `--store <name>` to read another store, such as a Bot's.
- **Delay automatic consolidation**: `memory.defer_unattended_consolidation` (off by default) makes automatic consolidation wait for your next message, or for 120 rows or 24 hours, so tabs driven only by automation are not billed a pass after every wake.

### Recall for agents

- **Search modes**: the agent can set `mode` on `memory_recall`: `words` searches by word, listing memories that hold a named identifier newest first, `meaning` searches by meaning, `exact` finds memories that name an identifier, `latest` lists the newest on a subject and `browse` lists keys under a prefix, while the default `auto` ranks as before.
- **Recall sources**: in `open` mode the agent's `memory_recall` tool returns one of a Bot's memories with the conversation turns it was recorded from, while that conversation is still readable, and in a chat with no Bot the `words`, `latest` and `exact` modes also search that chat's own notes.
- **Closest matches**: when no memory holds every word of a words search, the agent gets the memories that match the most words plus a list of the words no memory holds, every recall says how long it took, and a Bot paging through long memories with `memory_list` gets a whole page and the offset to continue from.

### Memory upkeep

Memory Index Mode in Settings > Advanced is now on, including after an upgrade from an install where it was off, and if Kiro Crew cannot add the index library, recall still works and the log says why. When your computer is idle and has memory to spare, Kiro Crew finishes preparing memories for search, repairs search entries of the wrong size and retires episodes with no text, and the daily upkeep removes the search entries of deleted memories and compresses every backup but the newest, and every backup still lists and restores from Settings > Memory.

### Memory graph

- **Every memory on the map**: the Graph tab of Settings > Memory groups every fact, lesson and experience into named topics, and you can tap a memory to open its details or draw a box around several to see them in the Memories list.
- **Recall as it happens**: memories light up on the graph when a recall or a new session reads them, and the graph's own test button gives way to the Memory page's Test recall.
- **Copy to another Bot**: select memories in the Settings > Memory list or on the graph and choose Copy to… to copy them into another Bot's memory, and Undo takes that copy back.

### Knowledge extraction harness

On the Knowledge page's Settings tab, Extraction harness picks which agent harness reads your documents (`knowledge.extraction_backend`). Default follows Settings > Agent Harness, and your chats do not change.

### Skills

- **Skills in the terminal**: `kirocrew skills list` prints the pending skill candidates (`--live` for the live skills, `--all` for both, `--json` for script output) and `kirocrew skills show <slug>` prints one candidate, while approving and dismissing stay in the dashboard.
- **Skills a worker lacks**: a Bot or conductor asked to use an installed skill checks whether its worker can reach it and says who can add one it lacks.
- **Find overlapping skills**: the Skills tab on the Capabilities page has a Find overlapping skills button that lists which pending skills overlap live ones, and each pending skill row names its related skills, without changing any of them.

### Sessions

- **Chat expiry per folder**: a chat folder's settings dialog has a Chat expiry time (hours) field, and a chat in that folder or a subfolder without its own value moves to Older Sessions once idle that long, checked hourly, while pinned and busy chats stay.
- **Start where you were**: Settings > Chat > Sessions > Use the Previous Chat's Working Directory for New Chats (off by default) makes New open a chat in the working directory of the chat you last had open, and says so when that directory can no longer be used.
- **Compact idle chats**: under Context in Settings > Chat > Advanced, Compact Idle Chats Before Cache Expiry (off by default) and Idle Compaction Minimum Context (%) let Kiro Crew summarize a long idle dashboard chat just before its prompt cache expires, so your next message in it costs less.

### Titles and defaults for new chats

- **Title Instructions**: under Settings > Chat > Sessions, Title Instructions lets you describe in your own words, up to 1,000 characters, how automatic titles read for dashboard chats and for Slack and Telegram conversation names, with Reset to default and See the full prompt, and you can also set it in `dashboard.title_instructions`.
- **Approval Mode for New Chats**: under Settings > Chat > Sessions, Approval Mode for New Chats starts the chats you open from the dashboard on Normal or Reads (`dashboard.default_approval_mode`), and when your organization's security policy blocks Reads, the control shows Normal and cannot be changed.
- **Since you left briefs**: under Settings > Chat > Sessions, Since you left briefs decides whether returning to a Bot thread or a conductor mode chat posts a catch-up brief, and it is now off by default, while a choice you already saved still applies.

### Get a closed chat back

A chat folder's menu, its right-click menu and its board column menu gain a Recently closed submenu listing up to five sessions closed from that folder, newest first, and picking one reopens it. Dragging an unpinned session onto the pinned rows in the sidebar pins it where you drop it. To close every session in a chat folder but keep the folder, choose Close all sessions in the folder's menu, just above Delete folder.

### See where a chat was forked

When you fork a chat, the original chat's transcript shows a Forked into line under the message the fork starts after, with Show all once there are more than two forks. The fork's parent tag opens the original chat, in Split View too.

### Code in the composer

- **Paste code as code**: code you paste into the composer is sent as a fenced code block tagged with its language; turn off Paste Code as a Code Block under Settings > Chat > Composer (on by default) to stop this, or press Cmd+Shift+V or Ctrl+Shift+V to skip it for one paste.
- **Edit code before you resend**: Edit & Resend on a message of yours that holds code opens each code block in a code editor between text boxes for the prose, with a Code view and Plain text switch.
- **Attachments in one row**: the composer shows attachments and uploads in progress as one row of same-size tiles in the order you added them, each with one X to remove or cancel, and an upload that fails shows Upload failed with the HTTP status.

### Your own rewrite rules

Under Settings > Chat > Composer, Optimize Prompt Instructions lets you read and edit the rules and examples Optimize prompt uses when it rewrites a draft, and offers Reset to default and See the full prompt. You can also set these instructions in `agent.optimizer_instructions`, up to 4,000 characters.

### Share and copy

- **Share to Kiro Crew**: with the dashboard installed as an app, sharing text or a link to Kiro Crew from another app's share sheet opens a new chat with it in the composer, unsent.
- **Copy a message link**: each hit in the Search all chats dialog, opened from the sidebar's search menu or its shortcut, has a Copy link button that copies the message link without opening the chat, and Resume on a link to a closed chat opens it at that message.
- **Copy as Markdown**: select text in a Markdown file's rendered preview, in the file panel or on the Artifacts page, and choose Copy as Markdown beside Copy to copy the source with its headings, lists, links and code fences.

### High contrast

Settings > Display has a Contrast setting. Normal keeps your theme, Follow system shows the High Contrast theme while your operating system asks for more contrast, and Always high uses it all the time. Your chosen theme is kept, and comes back when you set Contrast to Normal.

### Watch your credits

- **Credit spike alert**: while the dashboard is open, the bell tells you once a day when today's credits reach the multiple of your recent daily average set in `telemetry.day_spike_factor`, such as 3 for three times, and the default 0 keeps the alert off.
- **What sub-agents spend**: the Spend tab of Settings > Developer > Telemetry shows a Sub-agents tile beside the credit total and a Sub-agents column with what each session's sub-agents spent.
- **Spend by folder**: the Spend tab of Settings > Developer > Telemetry shows Credits by folder, or Cost by folder, which adds up each session's spend under the sidebar folder it is in now, with sessions in no folder under Unfiled.

### Codex plan limits

Settings > Overview > Usage gains a Plan Limits card whose Codex row shows how much of each plan window is used, turning red near the limit, with what is used, what is left and the reset time on hover, focus or tap.

### Save a chat as an eval

`kirocrew eval capture <chat key>` saves a recorded chat as an eval scenario file in `./evals/`, seeding tool assertions for each of your messages, with credentials redacted and incognito chats never captured. `--out` picks the file and `--force` replaces one.

### Schedules

- **Earlier runs in History**: a job set to Reopen the chat tab empty after you close it on the Schedule page now lists its earlier messages in History as a chat of their own, titled like the tab, which you can open and reply in.
- **Scheduled job captions**: `kirocrew cron add` and `kirocrew cron update` take `--header TEXT` to replace `Cron: <name>` at the start of a job's result posts, `--no-header` to omit it and `--header=` to restore `Cron: <name>`.
- **Never runs**: a schedule whose cron expression matches no calendar date, such as `0 0 31 2 *`, shows a Never runs badge and note on the Schedule page and a never runs line in `kirocrew cron list` naming the fix, instead of looking Ready.

### MCP servers

- **Switch servers together**: in the MCP Servers list, open Switch all beside Probe MCP servers, choose All off or the new All on, then press Apply.
- **What All on selects**: All on selects the built-in and app servers, plus any other server you turned off since opening the MCP Servers list whose launch settings are unchanged.
- **Sharing explained**: on the MCP Servers page's Sharing view, a server row's Details says whether the server runs through the gateway as a shared server.

### MCP Apps on Kiro Agent

- **Apps from every server**: on Kiro Agent, MCP Apps render for the servers the engine connects to on its own, including URL-based servers, the agent's own MCP config and Powers, with nothing to turn on.
- **Questions from an app**: when a server asks you something during an MCP App's own call, such as a form or a link to open, the question appears as a card at the end of the chat even while the agent is idle, and the app's call waits for your answer.
- **Registry mode for a fleet**: a top-level `mcp_registry_mode: true` in the security policy turns MCP registry mode on for every machine that reads the policy, and a machine's own `agent.mcp_registry_mode` cannot turn it off.

### Sign-ins

- **Sign in to an MCP server**: a Kiro Agent chat whose MCP server is waiting for a sign-in shows a Sign in item for that server in the session menu's MCP list.
- **Allow yourself on Feishu or Webex**: when Feishu or Webex has no allowed user set, the session's connect menu offers Add your Feishu open_id or Add your Webex email, which opens that channel in Settings > Messaging Channels at the allow list.
- **Keep the login**: when the agent's browser asks you to sign in to a site, the sign-in sheet's Save to Secrets store box is ticked by default, so the login is kept unless you clear it.

### Switch Kiro profile

If your company sign-in has several Kiro profiles, choose Change Kiro profile on Settings > Kiro account to switch profile without signing in again. A chat on that sign-in starts a new agent on the new profile before its next turn, and credits are then read from the new profile.

### See which secrets are due for rotation

Set an optional Rotate by date when you add or edit a secret in Settings > Secrets. Once the date passes, a Rotation due chip appears on the secret's row and in its pane.

### The agent's browser signs in to more sites

With the edition's sign in turned on under Settings > Browser, the agent's browser finishes signing in even when a page starts its own sign-in or moves to another site, then opens the original page or the sign-in's landing page once, without starting the sign-in over. When the edition cannot sign a site in for any reason, the browser goes on to the sign-in page with the session the edition gave it, as it did in 0.13, instead of stopping on a blocked page, also when the site's sign-in button posts a form there. After you renew your sign-in on this computer, or when a sign-in cookie expires, the browser picks up the fresh session before it signs in again, the agent is told what to do when this computer's own sign-in has run out, and the edition's sign-in row under Settings > Browser no longer shows 0 cookies applied for a provider that signs each site as it opens.

### Slack

- **Pick several**: in Slack an options card ends with a Choose several… button that opens the multi-select dialog in one tap, and a card with ten choices keeps all ten.
- **Settings that say what is saved**: Settings > Messaging Channels > Slack shows the values actually in use, marks each control waiting for Save with Not saved yet, saves switches the moment you flip them and offers conductor mode as Off, Code channels only, or Threads and code channels.
- **Pull requests in code channels**: in a Slack code channel, up to 10 open pull requests get their own PR tab, which shows the pull request once the Slack Code GitHub App is installed on its github.com organization, and the channel's sidebar status sums them up as blocked, open, draft, merged or closed.

### Discord

- **Ask Kiro about a message**: once the `applications.commands` scope is installed, people in `allowed_user_ids` can right-click a Discord message, or long-press it on mobile, and choose Apps, then Ask Kiro about this, to get an answer about that message in the same DM or approved thread.
- **Pick several**: in Discord an options card has a Choose several… menu that sends every choice you tick as one answer, and a list of more than 20 choices shows as menus of up to 25 choices each, up to 125 choices in total.

### Apps update themselves

Settings > About gains Installed app updates with Update apps automatically (off by default), which checks every 6 hours and installs a new version once the app is idle, while an update that asks for new permissions waits for you. An app's page has its own Update automatically choice to override it, and `kirocrew app update <name>` updates one app from the terminal.

### App rows and startup code

- **App row menu**: an app's row in the sidebar has a full actions menu with Open in Library, Mark notifications as read, Disable, Unpin and Uninstall…, and marks an available update, a needed migration or a backend that keeps failing.
- **Run on dashboard load**: an installed app's page has a Run on dashboard load card that says whether the app's startup code is Enabled, Approval needed or Not running, and gives the terminal command `kirocrew app startup <name>` to approve it, or the same command with `--revoke` to withdraw approval.

### Apps that run gh and aws for you

When you install an app, the trust prompt lists the GitHub commands it runs with your gh sign-in and the AWS commands it runs with your AWS profiles. A command an update adds waits for your approval on the app's page. An AWS command that costs money runs only after you confirm that service for that account.

### Apps ask before they act

- **Waiting permissions**: an enabled app with permissions waiting for your approval shows Permissions waiting for approval on its Library tile, its sidebar row and the App Store's Updates tab, whose Review permissions button opens the app's page; after an update the bell also names the app, and `kirocrew app list` shows waiting in its PERMISSIONS column.
- **Tools for your agents**: a third-party app's agent tools reach your agents once you approve them, as the install card lists them under Tools for your agents, the app's page asks only for tools still waiting, and an update that adds or changes a tool holds back just that tool until you approve it again.
- **MCP inventory and workflows**: the trust prompt and install summary list two new app permissions, `permissions.mcpInventory` at App SDK level 25, which lets an app list your MCP server and tool names but never their launch settings, and `permissions.workflows` at level 35, which lets an app start, read and cancel its own runs of the Dynamic Workflows it ships.

### For app builders

- **Wildcard API paths**: an app's `permissions.api` entry can use `*` as one path segment, such as `/api/crons/*/enable`, and the trust prompt and the app's page explain what it covers.
- **Gateway file helpers**: App SDK levels 21 and 22 let app backends call the gateway's own file and path helpers, including retrying reads and renames on Windows, owner-only files, lock files, Node lookup and cleanup of git's leftover temporary pack files, and level 27 adds writes through a pinned parent folder, a process liveness check and a fresh read of the app's own cron jobs.
- **GitHub and AWS commands**: App SDK level 32 adds `permissions.githubCli` for the GitHub commands an app runs, level 33 adds `permissions.awsCli` for the AWS commands it runs, and level 51 adds `ctx.aws_cli.harden_bucket`, which locks down an S3 bucket the app just created through the SDK.

### For app builders: chats and AI

- **Chat slots**: App SDK level 24 lets an app open chat slots on a named agent and folder, list them, read their status, switch their model and revoke their trust, level 30 writes and reads the app's own entries in a chat slot's crew log, and level 52 adds the model pick and a queued retry to a slot's status.
- **AI requests and context**: at App SDK level 26 an app can make a single AI request billed to the person the request names, and it can also read the data home's location, the dashboard's model list, the agent roster and the UI language.
- **Drafts and follow-ups**: at App SDK level 42 an app's `ChatPanel` takes `hide={['followUps']}` to draw its own follow-up chips, its ChatEmbed shows a reply's Add to chat as a note chip, and a `POST /api/chat` that sets `"hold_for_draft": true` is answered 409 with a retry time while a person has an open draft in that session's composer.

### For app builders: running code

- **MCP tools and long-lived programs**: App SDK level 28 serves an app's own stdio MCP tools checked against their input schemas and lets an agent MCP policy entry set `neutralizeAmbient`, and level 29 keeps a long-lived sandboxed program running behind `permissions.sandboxedChildren`.
- **Local callers**: App SDK level 31 tells an in-process route that a local Kiro Crew process sent the request, and level 34 lets an app read the gateway's live-target pointer when its permissions name that exact route.
- **Pod commands**: App SDK level 31 adds `kirocrew pod url --json` and `pod logs --json`; at level 49 `kirocrew pod status --json` prints the checkout a pod is pinned to and whether it is built; at level 56 `kirocrew pod down <name> --expect-checkout <path>` stops a pod only when it is pinned to that checkout.

### For app builders: Bots, turn pools and your data

- **Bots of its own**: App SDK level 36 adds `permissions.members`, which lets an app create, run and retire Bots of its own without touching one a person or another app made, and level 37 lets an app pause and revive its own AutoNudge loops.
- **Turn pools**: with `ctx.turns.pool()` at App SDK level 38, each of an app's agent tasks gets its own session, work folder, model and effort setting under a per-app limit, and `ctx.chat_launch` at level 40 opens a new chat that resumes one of those turns.
- **App access to your data**: approving `permissions.hostData` at App SDK level 39 lets an app read your artifact library and read or edit your AWS deploy profile list, and at level 41 the trust prompt lists each redacted copy that `ctx.host_exports` places in the app's own folder.

### For app builders: Slack

- **Slack messages**: App SDK level 50 adds `permissions.slack`, shown at install, so an app can post and edit its own messages in a Slack channel you set up and reply in threads it started.
- **Link a thread**: at App SDK level 58, an app can use `ctx.slack.link_thread` to connect one of its own chat slots to a Slack thread it posted, so replies in the thread reach that chat and the chat's turns show in the thread.

### For app builders: unattended tasks

- **Narrow a pooled task**: at App SDK level 43, `ctx.turns.pool().run` takes a tool allowlist that only narrows the agent's own tools, plus a step cap and a credit cap, and the result reports credits, steps and which cap stopped the task.
- **Run with nobody watching**: App SDK level 44 adds `permissions.unattended`, which the trust prompt shows and an update holds until you approve it, so an app's own agents can run pooled tasks unattended, approving only allowlisted calls on files inside the task's work folder and refusing every other call.
- **Clean up its own artifacts**: an app can delete the artifacts it created through `DELETE /api/apps/{name}/artifacts/{slug}`, with no `permissions.api` grant and no reach into any other artifact in your library.

### For app builders: status and helpers

- **Chat status**: App SDK level 45 adds `onStatus` to an app's `ChatPanel`, which tells the app whether the panel's chat is opening, shown, failed or gone, and level 47 gives ChatEmbed the same callback.
- **Embedded chat updates**: an app's ChatEmbed calls `onRead` each time a read of its session completes and takes pushed updates instead of polling for the slots the app's approved `permissions.events` covers, and each slot keeps its draft and paste chips across a switch to ChatPanel, a remount or a reload.
- **File and program checks**: App SDK level 46 gives app backends `read_prefix_nofollow`, which reads the start of a file without following links, and `vetted_executable`, which runs the gateway's own check on a program the app found, level 48 adds `stricter_sandbox_mode`, the stricter of the agent's sandbox tier and a floor the app names, and level 54 adds `ctx.sealed_record`, one record per app that only the gateway writes.

### Apps stay in their lane

- **Workflow calls**: when an app, or a cron job or sub-agent it owns, calls the workflow routes, the refusal says why and points to `ctx.workflows` as the way to run the app's own workflows.
- **Its own agents only**: an app's agent turns run only that app's own agents and resume only conversations that app opened.
- **Scheduled jobs**: Kiro Crew refuses to save or run an app's model-turn cron job that does not name one of the app's agents, and refuses to install or update an app whose script cron job is not written as a Python file and function.

### Files, Papyrus, Spec Builder, Research Lab and Code Review Sage move to the App Store

Files, Papyrus, Spec Builder, Research Lab and Code Review Sage now update from the App Store like any other app instead of shipping inside Kiro Crew, and you keep your app data. If you were still using a built-in copy, restart Kiro Crew once to get the app back.

### Long chats stay fast

Opening a long chat transcript no longer stalls while earlier long turns render. In a chat with thousands of messages, a streaming reply shows as it arrives. When you resume, replay, cancel or end a chat whose transcript is over 16 MiB, the gateway's memory no longer jumps by hundreds of megabytes.

### Quicker pages

- **Theme and scrolling**: a browser opening the dashboard for the first time draws your theme at once instead of restyling the page a moment later, and the list in Settings > Memory scrolls smoothly through thousands of memories.
- **Switch agents**: after you switch a chat to another agent, your first message no longer waits for the new session to load.

### A calmer gateway

On a many-core computer a busy gateway no longer keeps most cores spinning during memory, lesson and history search, unless your own `OPENBLAS_NUM_THREADS`, `GOTO_NUM_THREADS` or `OMP_NUM_THREADS` says otherwise. On Linux without a CPU controller in the systemd user slice, agent runtimes and their builds run at a lower priority than the gateway. On Linux the gateway also holds about 100 to 170 MiB less memory under load, unless you set `KIROCREW_MALLOC_ARENA_MAX`.

### Desktop app

- **Pop out a Remote Crew**: in the desktop app, Pop out to window in a Remote Crew opened through the relay opens a desktop window on that Crew's own session, and those windows close when the Crew's tab closes or the Crew is unloaded.
- **The right build for your Mac**: a macOS desktop app installed from the universal DMG now updates onto the build for its own Mac, Apple Silicon or Intel, instead of downloading the universal build every time.

### Remote Crew icons

Each Remote Crew gets its own icon in the crew switcher and on its chip, with its connection state as a corner mark. You can change the icon in the crew's row in Settings > Remote Crew.

### Team Crews and usage data

- **Helm chart**: a `kiro-crew` Helm chart, published to the project's GitHub container registry with each stable release, runs a team Crew on Amazon EKS with its workload identity as its Kiro credential.
- **Gateway image**: the Kiro Crew gateway Docker image now starts from Amazon Linux 2023 on public.ecr.aws, pinned by digest.
- **First-run steps**: while usage data sharing is on, Kiro Crew counts each first-run step a new person finishes (the first page, Import setup, the Customize tour and the first message) as one anonymous product metric, and records nothing with usage data off.

### Notable fixes

**Bots and harnesses.** On the Kiro CLI harness Bot chats start again instead of failing with "Agent mode 'kirocrew-mate-conductor' is not available", and on the Claude Code harness thinking shows again. Sessions on the OpenAI Responses provider that mount the Bot tools answer again instead of replying empty, and a Bot's own chat, or a chat on the conductor, pipeline conductor or security conductor, on Claude Code, Codex, pi or OpenCode starts only the MCP servers Kiro Crew mounts, not the ones in that harness's own config. On Claude Code a turn that uses the agent's browser shows the browser live view card, `KIROCREW_CC_PERMISSION_MODE=auto` starts sessions in Claude's auto permission mode where the adapter offers it, and a CLAUDE.md that shows an @AGENTS.md line inside a code block no longer leaves AGENTS.md out of the steering, while on Codex a tool call Kiro Crew refuses shows as a refused row and the agent carries on.

**More harness fixes.** On Claude Code with claude-agent-acp 0.109.1, Kiro Crew's session tools such as questions, renames and monitors take effect again in the dashboard and in channels. A Bot whose agent spec declares no tools now starts a plain chat on Claude Code, OpenCode, Goose, DeepSeek, MiMo Code and pi instead of being refused. On OpenCode a sub-agent starts only the MCP servers its spec grants, not the ones in OpenCode's own config, and on Google Antigravity a chat keeps running after the agent writes a new file you allowed or another step of an allowed turn hits an error.

**Claude Code versions.** Kiro Crew installs and tests claude-agent-acp 0.113.0, and a claude-agent-acp release outside the tested range opens its error with the command that installs the tested one. On Claude Code with claude-agent-acp 0.114.0 a claude launcher that adds its own `--settings` no longer makes every session fail, a chat started on a busy computer keeps Kiro Crew's tools, and a chat that ran a sub-agent keeps its reasoning effort when it restarts.

**Claude Code turns.** On Claude Code a turn that runs a Workflow with long-running agents finishes with its reply, each /loop wake-up turn ends when its cycle finishes, and a step that calls one of Kiro Crew's own tools shows its plain title, such as List sessions.

**Codex, DeepSeek and Kiro Agent.** On Kiro Agent a message that is only a prompt command the engine offers, such as `/agent-sop:canary`, runs that prompt, and DeepSeek Harness sessions start again with dsh 0.2.2. When your Codex allowance runs out or you reach your Kiro overage limit, the chat shows the usage limit card and moves to the next backend that `agent.acp_failover` lists for usage limits. On Kiro Agent a model call your organization's model gateway refuses shows the gateway's own message instead of a Kiro sign-in card, and a stopped Google Antigravity chat says only to start a new chat.

**Claude Code, OpenCode and Antigravity.** On Claude Code an expired or unreadable credential, such as a Bedrock token, shows one error card in the dashboard language, and a session in a repository with no `.claude` folder no longer leaves an empty one behind. Importing your Claude Code setup also brings in the CLAUDE.md and rule files in each project's `.claude` folder, and lists a rule limited to certain paths as not imported instead of applying it to every chat. On OpenCode a slow approval check during a cancel no longer restarts a healthy session and resends your prompt, and the Google Antigravity card in first-run setup and Settings > Agent Harness shows this computer's install steps and download link as text.

**Bots and conductors.** The first Bot is named Bot everywhere it is listed, the Crew API reads a Bot as busy while a channel turn runs as it, a Bot's chat no longer draws the model, credits and time line under replies whose steps it hides, and the Create a bot and Import cards no longer list the default template's tools under Runs without asking. A conductor chat whose patrol you paused from the goal popover leaves it paused, a conductor's goal stays under its length cap so later updates are not refused, and a Conductor Mode chat whose work ledger read fails says it could not read the ledger, with the error, instead of saying it holds none. In the dashboard, Slack, Discord and Webex your own messages still attach a picture whose path they name, but a Task Runner plan or review sent to a chat, a Bot's hidden turns, a reply from a Bot's Dashboard tab button, an automation notice, a sub-agent completion and a monitor or nudge wake no longer do.

**A Bot's sessions.** A Bot's Sessions tab has one switch, Show <name>'s sessions in Sessions, off by default, so the sessions a Bot opens show in its side panel unless you turn on that switch or Show every bot's sessions in Sessions.

**More Bot and conductor fixes.** A renamed Bot's open chat takes the new name at once unless you titled it yourself, and when a Bot's agent file was changed outside the editor, the Approvals section of the bot editor offers Review change again. In a Conductor Mode chat the Board keeps the Status or Workers view you chose when you come back from a worker's chat, a workflow result tab opened for a closed conductor chat can no longer turn off that chat's Conductor Mode, and in a Docker install built on a Python base image a conductor on the pi harness reads its work ledger again. Deleting a Conductor Mode worker chat frees its item on the Board for the conductor to hand out again, a `/model` you picked in a Bot's chat stays when you save the Bot for a rename, a crewmate's log read with `session_read_message` keeps its newest rows, a worker report whose reply arrived late is recorded once, a Bot reading a long goal with `goal_read` gets the whole record, and an agent reading an artifact too long for one tool reply is told how much is shown, so an edit does not save a cut copy back.

**Bot models and dashboard notices.** The Bots list shows the model a Bot sets for itself, from its own setting or its template, and says Inherited only when it sets none. On a Bot's Dashboard tab, the notice that live values stopped updating clears after the next successful read, and the notice that an older page is kept clears once the Bot rolls back the page that failed.

**Bot pages.** When a Bot's memory file is missing, the bell says so and names the `kirocrew memory restore` command with the newest backup, and when the bot editor's Approvals section cannot save because the agent file changed outside it, the notice names that file. A Bot answers worker reports, your actions and its upgrade and rebind notices in the dashboard language, and after you press Run in terminal on a code block in its reply it asks you for the result before relying on it.

**Conductors.** A Conductor Mode chat no longer restates its open question on every patrol wake, and it offers more work in one plain sentence, keeping option chips for questions only you can answer. A conductor busy when two worker reports arrive gets both in its next wake, and one checking a pull request no longer sends good work back as failed when `gh` cannot list the checks. Before asking you to approve, cancel, merge or re-run something, the agent reads its current state instead of repeating an earlier report as current.

**Agent tools.** On this computer or on a Remote Crew, `get_chat_session` gives an agent whole messages from a long chat and tells it how to read the rest, and `artifact_get_comments` shows the passage each comment is anchored to. When a `session_broadcast` to many slow sessions runs out of time, its reply names the sessions it did not reach. Through `POST /v1/chat/completions` and `POST /v1/responses`, only the request's last user message attaches a picture whose path it names.

**Notifications.** Runs nobody started by hand, such as sessions a Bot dispatches, scheduled jobs, monitor wakes and sub-agent reports, no longer chime or toast when they finish, and a turn that stops on an error or waits on you plays the Approvals and questions sound. Routine notifications, such as a new skill candidate, a repeat of a scheduled job failure already reported or a monitor reaching its goal, show in the bell without a sound. Conductors show times in your own time zone and include the zone's name, and a Crew Mode conductor that cannot be used is reported in the bell once instead of every 15 seconds.

**Sharing MCP servers.** Turning sharing on for several servers, or Enable all shareable, restarts the MCP broker once instead of once per server, and adding a shared server to one more agent or removing it restarts nothing, with open chats picking the change up at their next turn. A server whose entry sets `"x-kirocrew-session-label": true` is never shared, with its MCP Servers row saying why, and a shared server gets the `agent.env` variables a per-chat server gets, without credential names. Project-scoped tools on a shared GitLab server work again and a URL or file URI argument reaches a shared server unchanged, external stdio servers are shared again on a host with a governance profile, and a broker restart in the middle of a long turn no longer refuses that turn's tools that need to know which session is calling.

**Starting MCP servers.** On Kiro Agent a server whose start failed on a shared engine is retried at the next turn, one whose credential helper is not installed is reported as a start failure, and a chat with many servers keeps waiting while the gateway starts them a few at a time. A start no longer fails because the computer slept, a server whose `timeout` is below 1000, such as 60 written in seconds, gets the default wait instead of timing out after 60ms, and an agent spec that cannot be read fails with a message naming the agent, the harness and the fix. A launcher that writes a fresh id into Kiro CLI's MCP settings at every start no longer makes Kiro Crew rebuild its agent specs.

**More MCP server fixes.** One MCP server whose starts keep failing no longer slows the start of every other shared server, and Kiro Crew clears the numbered copies Kiro CLI keeps of its agent specs, so servers no longer all fail to start once thousands pile up. The agent no longer says a server's tools are still starting when it finished connecting before your message, and on Kiro Agent the session-start notice names an app's own servers that did not start and no longer says a `"type": "registry"` server will not run in registry mode. Apply & Restart on the MCP Servers and Connections pages restarts shared MCP servers too, and names any that did not come back.

**MCP Servers page.** A local server that passed its last check and then fails to start shows as failed instead of keeping its green row and old tool count, and if you flip a switch, change a tool selection or choose Uninstall while Apply is running, that change waits for the next Apply instead of vanishing. Escape or a click outside the custom server dialog no longer throws away the JSON you typed. After you edit the script a shared MCP server runs, new chats get the edited server and its new tools, and on Kiro Agent a server set to `waitForReady` connects before the agent's other servers without starting each stdio server twice.

**Chat and the dashboard.** A chat turn whose request times out before any reply is retried and then moved to the fallback model instead of ending on an error, two tabs on one conversation share one model and reasoning effort, and a link to a closed session resumes it even while another session is open. Settings > About shows exactly one Restart, and the Git panel says when Git refuses a repository another user owns and points to Git's safe.directory setting. After reconnecting, the dashboard clears the Running label and timer of a tool call that finished during the disconnect.

**Turn limits and model changes.** On Kiro CLI a turn that stops at the agent's step limit says so and offers Continue, both in the dashboard and in channels. A request the model service refuses as improperly formed says to start a new conversation instead of suggesting `/compact`. Changing a chat's model or reasoning effort while a channel or scheduled turn starts on the same session waits for the next turn instead of failing the one starting.

**More chat fixes.** After you press Stop in a dashboard chat, its still-running sub-agents' reports wait for your next turn instead of restarting the chat on their own. A new chat's sidebar row no longer flashes Turn interrupted and Resume right after its first message, and in a long chat the pinned prompt banner shows your newest prompt on the first page. Downloading a file from a dead mount fails as a read error instead of freezing the whole dashboard.

**Opening chats.** A bookmarked `/chat/<session>` address opens the session it names, including one it names by title, and when that session cannot be opened, the page opens another chat with a notice saying why. The welcome screen no longer shows suggestion cards you already sent or cards for work your chats already finished. In a Shared Crew, a teammate no longer sees an owner authorization required error in the crew switcher on every page.

**Composer and transcript.** When a chat uses the model its agent sets instead of your Default Model, the composer's model chip says agent, files attached in the composer keep the name you attached them by on tiles, chips, the file panel and the prompt stash, and with Settings > Chat > Style Markdown While Typing on, a caret placed by dictation, the + menu or a picked @ or $ token is no longer lost while the composer loads. A crewmate's reply bubble fits its text the way yours does, a refused model or agent pick's notice on the Members page stays with its own chat, the couldn't load this preview card closes when the pointer leaves the link, and a chat tab reopened to show a cron or workflow result keeps its pin, tags and colour. In a chat's Changes panel a symbolic link carries a Symlink tag, the composer's model chip shows the agent template's model when a Bot shares the template's name, on a phone the composer's approval bar keeps the waiting tool's name readable, on a touch screen a session tab's close and pin buttons are easier to hit, Connect on one of a Bot's channel offers shows its spinner and error under that offer only, and a chat opened with Continue in Chat or Chat from a task run keeps its Plan: or Review: title.

**Reading a chat.** Opening, reopening or switching to a chat, Split View included, lands at its latest message unless you scrolled away yourself, and closing Split View brings the chat back where you were reading. An open thinking block keeps following the reasoning after the turn's first tool call, a long code block's header with its buttons stays at the top of the chat while any part of the block is on screen, and a security rule override card keeps its buttons in view in a short pane and takes at most half the window. A gateway restart no longer moves trusted idle chats to the top of the sidebar or marks them unread, a forked chat keeps a messaging channel's pictures after you delete its original, and deleting a chat also removes its older archived history.

**Live replies.** Opening a chat, returning to its tab or pressing Regenerate while a turn runs no longer hides or drops the text and tool rows that arrived meanwhile. A Split View or Bot chat pane opened mid-stream no longer shows the reply twice. A shell command that streams output keeps its spinner until it returns.

**Stopping chats and tool calls.** A Stop pressed as a chat opens no longer leaves a second card stuck at Stopping, and on Kiro CLI Stop ends a turn that kept running after an earlier stop or a timeout. A tool call that stalled, lost its backend or was stopped shows as finished when the next turn starts. When a stalled tool call is cancelled, a late answer from it no longer appears as the recovery turn's reply, and a Side Chat answer you stop keeps the text it already streamed.

**Long chats and line breaks.** An agent reply written one item per line keeps its line breaks in the chat and in a quoted reply's card, and resizing the window across the phone width keeps the line you were reading in place. After you reopen a very long chat, scrolling up continues from where the page ends instead of jumping to its first messages, and Export for import (JSON), Export as readable Markdown and Send a copy to another Crew include its older archived messages.

**Composer and header.** Picking several option chips under a reply joins them into the draft like a sentence, an agent can offer a follow-up chip that adds its label as your note without starting a turn, and Start in new chat on a follow-up card shows the gateway's reason when it is refused. The composer's branch name starts with a git branch icon, a Split View pane's project chip shows the branch name and its copy button, the chat header's Slack thread link sits right before Pop out, and with Title-Only Session Cards on, a card still shows its popped-out, incognito, released and pinned marks. Code blocks in replies no longer have the pencil that opened a scratch editor and keep Copy and Run in terminal, a chat's fallback title skips a prompt's opening code fence, and a screen reader reads out a message sent for you from outside the message box and every new message in an app's embedded chat.

**Composer and queue.** A chat you resume from History shows the messages still waiting to send, so you can send, edit or delete them, and when Edit & Resend is refused or fails, your edited text comes back in that chat's composer. Sending the same @kb search again searches the knowledge library again, and a queued message with a knowledge block you picked no longer shows the whole knowledge text in your bubble. A pinned message carries a Pinned · View pins mark that opens the chat's Pins tab, and in a chat that has messages the input box's Conductor mode switch is a lightning bolt alone.

**Dismiss cards and overlays.** The quick reply card of a session that needs you has a Close button and closes the moment you dismiss it. Escape clears all notification banners together, while for menus, dialogs, sheets, drawers, panels, hover cards, help tips and full-screen image viewers one press closes only the topmost one. With the chat side panel open, Escape in the message box closes the panel once nothing else in the composer takes it.

**The session list.** In a chat folder's settings, the sidebar's Clean up empty folders panel, its Close sessions and delete panel and the Skills tab's Trusted project folders, a cut-off path shows in full in a tip on hover and keyboard focus, and the session list's view switch button shows its name at once, while a chat tab waiting on your approval or answer shows the session list's shield or question icon. With the In progress or Recent status chip on, the chat you have open stays listed until you open another, and Settings > Display > Sidebar Colors has a Color the thread header switch (on by default) that drops the color band from chat headers when you turn it off.

**Sessions and sub-agents.** A chat on its own agent keeps that agent and model when a sub-agent's report makes the session reload, continuing a sub-agent that a restart cut off works again, a sub-agent run cut off by a planned restart or an update continues on its own once its parent chat is restored, and a sub-agent whose result the parent already received no longer shows that its result could not be delivered. A sub-agent whose backend went quiet after streaming text is reported with a note that it stopped after going quiet, `kirocrew chat --headless` no longer ends a run while its chat's background sub-agents are still going, and a session an agent creates with `session_create` or `work_dispatch` without a folder is filed in its creator's folder. Sending a message in a chat still being reopened in the background waits at most `agent.session_start_timeout_secs`, the memory watchdog no longer restarts a chat for the brief rise right after a turn, and a tool call in a restarted session no longer overwrites an earlier tool row's result.

**More session and sub-agent fixes.** A sub-agent that finished its answer delivers it to its parent even when its process stop could not be confirmed, `spawn_list`, `spawn_status` and `spawn_sub_agents` say a sub-agent you stopped was stopped, and one sub-agent whose start times out no longer halves how many agents can run at once. A watch on a pull request no longer runs out of time while your computer sleeps, and one that stops because `gh` or `glab` is missing or signed out names that tool and its sign-in command while the monitor panel keeps Restart and Clear in view. `search_chat_history` reads its `after` and `before` days in your configured time zone.

**Pages and settings.** The MCP Servers list's command or URL line and the Memory page's record key show their full text in a tip when cut off, the Alt+K shortcuts window and Settings > Shortcuts keep their switches in step, Settings > Computer Use keeps its form when the read after a save fails, and asking the guide about Kiro sign-in or switching account finds the card on Settings > Kiro account. On the Capabilities page's Prompts tab a second Use in Chat closes its Send to menu and a filter that moves the selection clears a stale Send to menu and Delete error, on the Knowledge page a late Archive no longer closes the item you are reading, and on the Artifacts page a late comment settles on the artifact it was written on. The docked terminal's header has its one-click Hide button again, a JSON file too large to load whole shows as source text instead of invalid JSON, the file panel's More options menu is no longer cut off, clicking a command bar row keeps the cursor in its field, the dashboard terminal's completion menu updates after an empty listing, cancelling a lesson draft in the Memory tab's Repeated failures card clears its note, and on Kiro CLI or Kiro Agent the dashboard pauses its automatic titles, tips and suggestions for a minute after Kiro's per-user rate limit, so they do not add to your request count.

**Unsaved edits.** The Steering, Workflows and Skills tabs of the Capabilities page, and the Projects page, ask before they throw away an edit you have not saved. Settings > Developer > Config asks before another Settings tab or another row of its list throws away an unsaved agent config edit, naming the file, and the Steering editor, the agent config editor and a file edited in a chat's side panel ask before a reload or a closed tab throws one away. A note typed in Report a Problem is no longer lost when Escape or a click outside closes the dialog.

**Workspace and Artifacts files.** After you click in a file opened from a Bot's Workspace tab, Page Up, Page Down, Home, End, Space and the arrow keys scroll it. When the server refuses to delete a folder on the Artifacts page, the page's error banner says why. A chat's Files panel Edited view keeps re-reading after a failed read, so it recovers on its own after a gateway restart or a dropped link.

**More pages and settings.** On a phone, chats fill the screen to the same edge margin as Settings, the Artifacts page's canvas keeps a shape's connect dots reachable when it sits on a bigger shape, the Knowledge page indexes every folder source in turn instead of letting the first busy folder take every pass, and a safe pattern in Text Link Patterns under Settings > Chat > Transcript is no longer refused as too slow. The Git tab, the recent and favourite project lists and Run in a separate copy keep working while file lookups are slow, creating a worktree works again on git older than 2.36, and with Claude Code on Bedrock a model listed by its Bedrock ARN saves as your default. The App Store Library no longer offers an update for a locked or app-managed app, a chat's Changes panel that cannot load a pull request offers Open pull request beside Retry, and with Play sound on new notifications off a theme pack's sounds no longer play.

**Settings pages.** Settings > Overview no longer shows the Sessions, Messages, Subagents and Lessons tiles or the WakaTime summary card, while the Usage card still shows today's sessions and messages and the WakaTime key's pane in Settings > Secrets has an Open WakaTime report link. The settings search entry for Pinned memory and the Settings > All settings rows for the memory embedding, history and repeated-failures keys open the tab of Settings > Memory where their controls are. `agent.model`, `dashboard.max_background_turns`, `resource_limits.xdist_auto_cap`, `mcp_gateway.read_buffer_limit_bytes` and `mcp_gateway.response_spill_threshold_bytes` set in `config.local.json` now take effect over `config.json`, and `agent.model` set to auto there removes a model pinned in `config.json`.

**Small screens and cut-off text.** A cut-off wake schedule in the bot editor's Schedules list, a governance policy value on Settings > Security, a person or invite on Settings > People and a path in the Skills tab's file viewer show in full in a tip on hover and keyboard focus. On a phone the Capabilities page's Hooks tab shows each hook as a compact block with its switch, a menu for Test, Edit and Delete and a sort picker, and on the Artifacts page the toolbar's view switcher no longer flickers.

**Files and tags.** A file or folder whose name starts or ends with a space opens, shows its own diff and lists its own git status in the file panel and folder browsers. A chat's tags that the tag list does not hold are hidden instead of deleted, so they come back after a restore, and when tags fail to load the tag picker, Manage tags and the board column filter say Tags couldn't load with Retry. Pressing Enter to confirm an input method candidate no longer saves half-typed text in the All settings field or commits the Browser panel's annotation note.

**Sign-ins and the sandbox row.** The Process Sandbox row on Settings > Security shows the sandbox actually applied to new sessions, reads Refused when this computer cannot build it, and says when your organization's security policy raised the level. Signing in to Atlassian from Connections asks for every scope its MCP server advertises, so its Jira and Confluence tools work after sign-in. When chats run on a harness that does not use an MCP server's sign-in, such as Claude Code, the server's row on the MCP Servers page says so instead of only showing Signed in.

**Channels and sharing.** A long reply split across Discord, Telegram, Feishu or Teams posts no longer cuts a link in half, a Slack reply with a table edited in after the stream stays a table, and a WeCom, Weixin or WhatsApp picture stays visible in the dashboard, while text an app or a follow-up card's Start sends for you goes in as context and no longer attaches a picture it names. A Conductor Mode chat on Codex gets its work ledger, a channel Stop now cancels your own message still waiting for its turn, Telegram's /model in a resumed conversation says the resumed session was not changed, the Teams settings no longer show Saved beside a rejected save, and a Weixin message to someone who has not written for a day arrives again.

**Channel messages.** With `messaging.dm_scope` set to `unified`, a Discord, Teams or Webex direct message that arrives while another person's turn runs waits for its own turn and answer instead of being folded into that reply. In a Slack Connect conversation, the agent receives the name and contents of each shared file or voice clip, with the clip transcribed. In Webex, when you send a message right after a file, the agent waits for the file and answers the message with it.

**Empty replies and stalled compaction.** On Telegram, Feishu, iMessage, WhatsApp, WeCom, Weixin, Teams and Webex, a turn that ends with no text now says why, such as a refusal or a stuck tool, as Discord does. On Teams, Feishu, iMessage, WeCom and WhatsApp, a `/compact` or an automatic compaction that has not finished stops after 2 minutes instead of keeping the chat busy.

**Cut-off and failed replies.** In Discord and Telegram a steered turn that fails or ends on a tool call shows its error instead of leaving the tool line last, and a Discord reply whose last part could not be delivered says so. A WhatsApp or Feishu reply cut off by a channel reload or a gateway stop still sends what it has, and the WhatsApp message then ends with the warning reaction instead of the hourglass.

**Channel formatting.** On Telegram, mirrored dashboard replies, scheduled job and sub-agent results and the compaction notice arrive formatted, bold italic or emphasis inside a link or quote keeps its formatting, and a `/cron`, `/spawn` or `/task` reply too long for one message arrives in several. A table reaches iMessage as one labelled line per row and spaced asterisks such as `0 9 * * 1-5` stay, and in every chat channel each row of the /cron list and /spawn list replies stays on one line. A dashboard reply mirrored to a linked Slack thread or channel chat no longer shows control tags such as keep-visible as text.

**Channel commands and status.** In Slack `@Bot !stop` and `@Bot !restart` run as commands instead of reaching the agent as chat, in a Discord server a command typed after mentioning the bot, such as `@Bot /new`, runs as that command, and in Weixin /stop stops a running turn. In Slack a queued message that a stop or Kill Now drops loses its hourglass, a double tap on a Telegram options keyboard answers once, and a WhatsApp group in rules mode no longer shows the agent typing on messages nobody addressed to it. After you turn off a channel such as Telegram, Settings > Messaging Channels shows it as not connected, a short WhatsApp reply no longer arrives twice, and Weixin's QR sign-in, messages and replies go through your forward proxy, honoring NO_PROXY.

**Shared conversations.** While someone you share Slack access with drives a conversation, that turn's tools cannot reach your other conversations, memory, lessons, artifacts, runs or schedules. In a Shared Crew chat each turn replies to the message that started it, and a Shared Crew message accepted just before a crash comes back after the restart with its banner, attachments and author marks.

**Channel approvals and threads.** Teams and Webex approval prompts show the tool call's arguments, so you can see what you are approving, and you can start a loop in a Discord DM again. A picture sent in a Slack thread linked to a closed dashboard chat shows when you open the chat again, and a Slack reply reaches a linked chat only from the channel the link names.

**Scheduled Slack posts.** When `--channel` is the only destination of a command or script job and its cron profile allows Slack, the job posts its output to that Slack channel.

**Schedules, tasks and sub-agents.** A script cron job can set the project, folder and agent of a session it opened and fork and close it, and a script job that calls an MCP server whose `args` is not a list of strings names that server. A scheduled turn that is retried and fails again opens its alert with how the retry ended, and in an unattended Task Runner run, from `kirocrew run` or a schedule, a step whose tool calls were refused for lack of a `hooks.auto_approve_tools` entry now fails the run with an error naming that setting and `kirocrew run` exits 1. A sub-agent that moves to the next `agent.acp_failover` backend shows that backend's model, one stopped at its turn or child limit records its last prompt's credits, and the Workflows app (off by default, enabled with `kirocrew app enable workflows`) opens a script step's transcript read-only beneath its row on the Runs list.

**Workflow steps.** If the engine stops an agent step early, the Workflows app marks the step as failed and shows why.

**Scheduled job list.** `kirocrew cron list` shows a failing job's consecutive failure count and last error. You can see whether you paused a job or it paused automatically. A job name or message that spans several lines stays in its row.

**Schedules and recurring tasks.** On the Schedule page a run you cancel after Run now shows Cancelled, sends no Job failed alert and is not counted as a failure, and editing a job whose interval is not a whole number of minutes, such as 90 seconds, keeps that interval when you save. Before you close or delete a dashboard chat that a scheduled script job reports to, the dashboard names those jobs and asks you to confirm. A HEARTBEAT.md task whose turn writes no reply, or whose turn the engine cuts short, stays in the file and runs again on the next beat.

**More scheduled job fixes.** A script cron job's call to a local MCP server that never answers raises a timeout the script can catch, and a script job that starts a session just as the dashboard renews its tokens is no longer refused. A command job refused with "No usable POSIX shell" is checked again after five minutes instead of failing until a restart, and a refusal because the sandbox failed its own check says to restart Kiro Crew once the sandbox works. Pressing Continue in a failed job's tab records the run as succeeded once the agent finishes, a fired one-shot reminder's notification offers Done, a job that runs several agents in turn alerts you, pauses and retries when it fails as a single-agent job does, an agent turn the engine stops early at a cap or on a refusal is recorded as failed with the reason, and `kirocrew cron add` and `cron update` refuse an agent job's model the gateway does not list, while `kirocrew chat --model` exits 1 naming a model the backend does not offer.

**Schedule fixes.** A notify-only reminder, such as remind me every weekday at 9, fires at its time instead of up to an hour late, and a one-shot job running while Kiro Crew stops or restarts keeps its History row and does not run twice. The Schedule page's calendar draws a job limited to certain days of the month or months only on its dates and moves to a new week when one starts, and in a time zone 12 or more hours ahead of UTC, such as Auckland, it draws each job on the right day. A script job whose function is `async def` fails with a note to use a plain `def` instead of passing without running, a job whose result fails to deliver counts each failure toward its limit, and when the job file cannot be read the agent's cron tools say so.

**Memory and voice.** After a gateway restart, memory consolidation of a long chat picks up where it stopped instead of re-reading and re-billing rows, and a span refused for a spent allowance or a rate limit is retried once the limit lifts. Voice's install hint names Kiro Crew's own Python, a computer with no prebuilt speech recogniser, such as the Intel Mac desktop app, is pointed to the Transcribe (AWS) provider or to turning voice off, `stt.provider` set to `transcribe` works through a forward proxy, and after you stop dictating the voice strip says Transcribing your dictation with a clock counting the wait. With streaming dictation you can keep typing, pasting and fixing words while you dictate, and the dictated words land at your cursor; on Windows, voice names with accents show correctly in the voice picker and stay selected.

**Memory names and recall.** Settings > Memory and the memory pickers call the shared store Global memory and a Bot's store by the Bot's name, and each memory that `memory_recall` returns carries the day it was recorded. While the Kiro Memory switch on Settings > Agent Harness, shown when Kiro Agent is chosen, is off, Kiro Agent chats use no Kiro memories, and the contradiction check after a lesson is saved no longer deletes lessons you wrote yourself. `kirocrew consolidate` waits while another Kiro Crew process consolidates the same session, then exits 0.

**Memory graph.** The Graph tab of Settings > Memory opens at once after an update and no longer reloads every 30 seconds when nothing changed, so it keeps your view, lights and selection. A pan or pinch keeps following your finger when the selection clears, a memory that changes topic lands on a free spot in its new topic, when zoomed in, each topic's name sits on one of its memories, and during a search a box you draw counts only the matches it lights. While the graph builds its layout, a progress bar names the step it is on, such as Reading memories.

**More memory fixes.** After a gateway start a Bot's memory graph builds its layout in the background, on Windows too, so its first open no longer waits for the build (about 5 seconds instead of 75 for a 92,000-memory store in our tests), and names stay on their memories while you pan or zoom with a finger or the graph rearranges. Memory consolidation no longer deletes an on-topic lesson you saved yourself, such as one added with `kirocrew learn add --applies on_topic`, and after Change directory a workspace's memory and lessons are read from and written to the new folder at once. In the bot editor's Memory section, the Explore memory card lists a whole group when you click its count.

**The agent's browser.** When an update breaks the browser install, new chats still get the browser and its first use starts the repair, and the agent's browser can screenshot, click and type in a Word on the web document, and a browser that hangs up mid-command lets the agent's tab attach again. On Windows, `browser.choice` `auto` tries Edge when Chrome has no remote debugging, and falls back to Kiro's own Chromium when Edge's policy turns debugging off. A page snapshot too long for the agent is cut at a whole line, and the agent is told how many elements were left out, so a reference past the cut no longer points at the wrong element.

**More browser fixes.** When the agent's browser opens a page, it now gives the page up to 10 seconds to respond before it reports that the open failed. While you hold the agent's browser, its live card's header has an Expand button and shows Open in Chrome only when the dashboard is open on the gateway's own computer, and the live card no longer lists the turn's steps, which the side panel's big view still lists.

**Install and sign-in.** `kirocrew doctor` repairs the side chat's read-only agent spec after an update moved the install and the gateway's hourly sweep removes a stale one, Kiro Crew waits up to 15 seconds for a saved workspace folder on a volume that mounts after login, and one that cannot be created is named in a warning with the folder used instead. On Linux kernels without user namespaces the machine's own user can sign in to the local dashboard again, a Docker install that signs in only with KIRO_API_KEY shows your plan in the credit reading, and the sign-in page says when a pasted URL may reach a different Kiro Crew and to run `kirocrew token` there. On a Linux host that does not let Kiro Crew track a process safely, the leftover-process and memory guard notices say the watchdog cannot end those processes, and decision requests to the hosted System One model or another remote decision endpoint go through a forward proxy, honoring NO_PROXY.

**More install and sign-in fixes.** The Sign in to Kiro Crew once card shows only when your next chat would fail without it, the top bar's credit reading shows loading right after you sign in to Kiro again, `kirocrew token` and the sign-in page name each Kiro Crew by a short id, with `KIROCREW_BIND=0.0.0.0` the desktop app stays signed in after a gateway restart, and with several Kiro Crews on one computer signing in to one no longer signs out the others still running. `kirocrew doctor` keeps internal log lines out of its report without `-v`, says why the memory runtime or the sign-in vault could not load, and in an AWS Session Manager shell prints a port-forward line, and sign-in no longer opens a browser on the remote machine. A `kirocrew` command run right after the gateway starts is no longer refused, a settings backup that macOS Finder compressed again now imports, `kirocrew snapshot` and `restore` carry your sidebar chat folders, tags, tag boards and recent projects, `kirocrew restore` refuses to run while a gateway is live on the port in `dashboard.url` or `KIROCREW_BOUND_PORT`, as it does on the default port, unless you pass `--force`, and with `KIROCREW_BASE_PATH` set a dashboard installed as an app opens at that path.

**Signing in with an API key.** When `KIRO_API_KEY` is set but ignored, the Sign in to Kiro Crew once strip above the chat says to set `agent.kas_api_key_sign_in` to true and restart. When Kiro Crew uses a stored sign-in instead of the key, the sign-in message and `kirocrew doctor` say to run `kirocrew kas logout` and then `kirocrew restart`. `kirocrew token` still works when the gateway's local socket file is stale.

**Linux service and updates.** On Linux, `kirocrew service install` refuses to install beside a running or enabled user-scope Kiro Crew service and prints the commands that clean it up. `kirocrew service status` and `kirocrew doctor` warn when the systemd unit still starts a Toolbox version folder that a later Toolbox update will remove, and say how to fix it. Check for updates in Settings > About works when your git credential helper is loaded only through an includeIf rule.

**Stop and restart.** While an app's folder is being removed or an update is switching over, `kirocrew stop` exits 75 without stopping anything, so you can try again once it ends. The same holds for `kirocrew restart` on Windows or on a gateway no service manager runs. On an installed service, `kirocrew stop` says the service starts again at the next boot or login and names `kirocrew service uninstall`.

**Updates and cleanup.** A release candidate build no longer shows an update prompt that cannot be closed when an admin's minimum version is below it, and on Linux `kirocrew tmp reclaim` no longer names exited processes or keeps every path because one exited mid-scan.

**Updating Kiro Crew.** A dashboard tab opened while Kiro Crew restarts onto an update loads the new version, and when an update removes the version folder a running Kiro Crew started from, a new chat says to quit and reopen Kiro Crew or run `kirocrew restart`. On a source checkout `kirocrew update` prints Still running with the elapsed time every 30 seconds during its long build steps, times out instead of hanging at git fetch on Windows, and finishes with a warning when kiro-cli cannot start. On macOS a service launcher that points into a Toolbox folder a later update removed is repaired at gateway start and by `kirocrew restart`, and `kirocrew service status` and `kirocrew doctor` name `kirocrew service install` when the launcher or its program is gone.

**Company sign-in and credits.** On a company sign-in, choosing a Kiro profile no longer overwrites a sign-in that finished meanwhile elsewhere, and when Kiro refuses or rate-limits the profile lookup after you approve, the sign-in card and `kirocrew kas login` say what Kiro answered and offer Try again. An account with more than a million Kiro credits, such as one on a shared credit pool, gets its credit reading, plan limits, `/usage` and credit alerts again. When a page may fail to open, the Kiro sign-in code screen, the Google or GitHub wait screen, the MCP Authorize step and the share dialog show the address to open or copy, and in the desktop app an expired dashboard sign-in renews itself while the open page keeps your unsaved input.

**Doctor and restore.** `kirocrew restore` replaces this computer's memory with the memory in the backup, instead of reporting success while leaving the old memory in place. `kirocrew doctor` reports the unowned scratch folders the cleanup sweep keeps and, when the temporary folder is held in RAM, the git checkouts and virtual environments left there, and removes none of them.

**Desktop app.** When an update removes the files the desktop app's own gateway serves, the app restarts that gateway instead of showing Dashboard HTML not found. When a release requires older versions to update, the desktop app and Docker containers show the update prompt too, a container's prompt shows the `docker pull` command, and the desktop app's Update ready dialog stays open until you choose Install when I quit. Windows opened with Connection > New Connection Window… come back after the app relaunches, and on Windows 11 with Smart App Control on the desktop app starts instead of staying on its loading screen.

**Remote Crew.** Cancel or Skip sign-in on a Remote Crew launch is kept across a gateway restart, `kirocrew cloud launch -y` no longer starts a second sign-in code, the Remote Crews list backs off while it is empty or failing, and `kirocrew cloud launch` that ends with Kiro signed out says so and names `kirocrew cloud login` instead of saying the crew is live. Cancel and remove the crew on a dashboard launch stops the AWS deploy at once while My Crews shows Cancelling, Removing and then Removed, a Fargate crew's form saves again after an invalid SSH or SSM Token TTL, and connecting to a crew whose machine behind a ProxyCommand is stopped says to start it first. A Remote Crew that is offline or still storing its dashboard token no longer raises a dashboard error report, the remote access tunnel keeps its connected time when the relay moves the connection without a gap, and on Windows closing a cloud connection frees the forwarded local port.

**Remote Crew restarts.** If an update is waiting to apply when you restart a Remote Crew, the restart waits for that update. When an update takes about a minute to restart the crew, you no longer see a failure while the crew comes back. With `instances.enabled` set to false, open dashboard tabs stop asking for Remote Crews twice a minute.

**More Remote Crew fixes.** In Settings > Remote Crew a failed launch's card has Show log with the machine's last output and can be closed, a cancelled launch reads Cancelled instead of Launched, and a cloud crew being deleted or stopped reads Deleting… or Stopping… instead of Connected. On a computer where an AppArmor setting stops the sandbox, such as Ubuntu 23.10 or newer, the AWS check alert in Remote Crew setup gives the command that fixes it to copy and says it needs sudo and a restart. Restarting Kiro Crew in place frees the local port of every Remote Crew connection, and updating or restarting a Remote Crew, or a dropped tunnel, no longer raises dashboard error reports.

**Cloud and Shared Crew windows.** Without `-v`, `kirocrew cloud` keeps routine log lines off the terminal and warns when a cloud crew will install main or when this computer's sign-in has expired. In the desktop app, a teammate's Shared Crew window that the relay refuses gets one fresh sign-in and reload, then says the Crew refused access and offers Check again. `kirocrew crew-bundle` packages a crew into a reviewed bundle for a remote crew image, with its own `plan` verb and `--help`.

**Cloud launches.** A cloud crew launched from a packaged install uses the release's prebuilt dashboard instead of building it, so the install finishes sooner. When AWS denies a launch for lack of a permission, you see a short explanation, with AWS's own text under Show the AWS error. After `kirocrew cloud launch` or `kirocrew cloud login`, the sign-in wait counts down and ends at its stated time.

**Remote crews and sessions.** The Remote Crews group in the crew switcher no longer lists this machine's own personal Crew. With the Session Environments feature preview on, a remote session's git clone, fetch and push go through your forward proxy when the gateway has no other way out.

**Security.** `tunnel.relay_lease_url` now accepts only the built-in Kiro lease hosts, hosts listed in `KIROCREW_RELAY_LEASE_HOSTS`, or loopback, and on Kiro Agent a chat no longer receives the skills of a checkout you have not trusted. More credentials are masked in saved text, the live stream and the security event log, an auto-approved third-party MCP call is refused when Kiro Crew recognizes a secret in it, host credential files stay protected on Claude Code in every permission mode, on Linux a read-only file stays protected even inside a folder a task can write to, and in a Shared Crew a session that is neither the owner nor an admitted teammate is refused on the task runner and sub-agent routes too. A program running in the sandbox can no longer resend, rewind or continue your chats or change your queued messages as if it were you, a tool you always allow asks again when its MCP server's command or URL changes, and a reply, comment or file shown in the dashboard stays inside its own message box instead of drawing over the window.

**Safer sessions.** On Claude Code, edits and new files aimed at another tool's or Kiro Crew's own protected configuration are refused in every permission mode, and an agent's prompt file can no longer be read from a folder where the GitHub CLI keeps its sign-in. A sub-agent's live card no longer shows part of a hidden value that arrives split across two pieces of text, and a dashboard link that carries a prompt, a Slack thread or a session acts only after the gateway accepts the link's token. On Kiro CLI a checkout's own agent spec that declares MCP servers or hooks does not start a session and says to copy it into your own agents folder, the agent's browser leaves a page that a redirect landed on a loopback or private address it may not reach, and YOLO approval mode takes effect even when you turn it on while a turn's events are being saved.

**Security settings and AWS.** While the security event log's signing key is too short to sign with, its row on Settings > Security shows how to repair it. On a host where Kiro Crew hands out no AWS credentials, the agent and your AWS card no longer tell you to sign in, and say the host may reach AWS another way your administrator set up. A settings import or `kirocrew restore` brings scheduled jobs back without the approval grants they carried, so a Bot's job asks for approval again on this install.

**Masked credentials.** On the Schedule page, renaming a job or changing its time limit no longer saves the mask over a webhook URL or key in its name or message. On the Artifacts page, Edit, Revert, rename and tag changes are not offered while a document, version, name or tag list shows a masked credential, so saving cannot replace the hidden value with its mask.

**Security log and refusals.** A refused tool call writes one entry in the security event log instead of two, and `kirocrew security events --by-type` prints how many events of each type the log holds and how much space they take. When a governance profile cannot be used and Kiro Crew falls back to refusing, the refusal names the profile, why it could not be used and the file to fix.

**Secrets and working copies.** Agents and the processes they start no longer inherit a Connections provider's client secret you set in the environment, and they can no longer read the key store that holds the gateway key you entered for KAS. `kirocrew snapshot`, `kirocrew restore` and a dashboard import keep their working copy of your data out of reach of sandboxed agents. During an app's agent turns, Kiro Crew masks credentials in the model's reply before the app's code receives it.

**Shared Crew messages.** In a Shared Crew, a line that imitates the sender tag no longer makes a message look as though it came from someone else.

**Shell restrictions.** The agent's shell checks the whole command line and refuses more commands that could reach outside its sandbox. It cannot stop or uninstall the gateway it runs under or remove scheduled jobs. A program in its sandbox can no longer change your scheduled jobs directly, and a `kirocrew cron` command that changes jobs is refused there with a pointer to the agent's cron tools.

**The agent's shell.** On Windows it asks before a command unless it can prove the command is read-only. Ordinary scripts, cache cleanups and a download piped into a checker such as `sha256sum` now run, while piping one into `sh` or `bash` stays refused, and a command whose repeated variables expand past 20 KiB is refused with a note instead of stalling the command check for minutes.

**Hook matching and results.** If a `hooks.json` hook's matcher is not text, Kiro Crew loads the hook with a warning but never runs its command; the event's other hooks still run, and a tool call the hook would check is refused with a reason naming the hook instead of a Python error. A `hooks.auto_deny_tools` rule on one tool no longer makes the server's other tools ask after a restart, and on Kiro Agent a spec that grants the shell with a scoped ask rule such as sudo asks only for the commands that rule covers. A postToolUse hook in an agent spec that Kiro Crew runs in kiro-cli's place receives up to 30,000 characters of the tool result.

**Hooks, governance and apps.** An agent's own preToolUse hooks now also refuse calls on `kirocrew eval` scenario turns and on an app's agent turns, a governance allow list no longer refuses a server's tools whose names contain a double underscore, on Claude Code with claude-agent-acp 0.113.0 or later a deny rule that names an MCP tool refuses it again, and a running app backend picks up a changed security policy without a restart. The App SDK's gh helper stays limited to the endpoints and the exact GitHub host the app declared, an app backend can start a sandboxed child by its bare name after its working folder is gone, and disabling an app or revoking its trust warns when job cleanup is incomplete but no longer when its cron jobs were removed cleanly.

**More hook fixes.** An agent's own preToolUse hooks now also refuse calls in Side Chat, in reply threads, on webhook agent turns, on a Crew Bot's channel turns and in a Slack thread that kept its original agent, its monitor wakes included. A hook command installed in `~/.local/bin` or Homebrew runs under the desktop app or a service, a hook in a folder whose path contains a plus sign loads, and on Kiro Agent a chat whose agent file refuses every shell command starts with a line naming the agent and the file.

**Hooks for Bots.** On Kiro Agent a chat whose agent is a Bot's own agent file, such as one `agent.default_agent` names, runs that file's preToolUse hooks on every tool call and every kind of turn, and a Discord or Telegram conversation that resumes a Bot's dashboard chat starts as that Bot, so its hooks check every call. On Windows hooks load from a folder whose path contains a space, a SubagentStop hook stays in its agent spec and is listed as not sent, and a refused hook change card has one Dismiss card control and an Ask for a new card link that puts the request in the message box without sending it.

**Windows safety and files.** On Windows, Kiro Crew's own commands start programs from PATH and never from the current folder, the agent's shell refuses a recursive delete of a whole drive or your home folder, deleting a chat no longer leaves its text behind when a scanner holds a file, a `hooks.auto_approve_tools` entry no longer also approves another spelling of the command, and a file rule applies to the same file however its path is written. A knowledge library, `config.json` or a saved prompt briefly held by a scanner or another program no longer stops the gateway, marks the config degraded or refuses the save. Restoring a session from the trash refuses an unsafe file in its place, and a Bot named after a device such as CON can be created.

**Windows processes and tools.** On Windows, Computer Use pressing a native button now clicks it and the agent is told why when no screenshot can be taken, and disabling or updating an app stops its whole backend tree. A session's processes and a Kiro Agent MCP server are cleaned up instead of left running after their parent exits, and `kirocrew pod up` refuses with the pid record and port when a pod may still be running. The browser recording skill stops at its 10 minute limit instead of hanging, and an agent hook too long for Windows to run is named in a notice when a session starts.

**More Windows fixes.** On Windows, `kirocrew stop` and `kirocrew restart` ask the gateway to shut down cleanly before forcing it closed, and `kirocrew restart` after an update waits for the updated gateway instead of reporting that it died. Approving, archiving or restoring an auto-skill while one of its files is held open no longer leaves it in two places, and converting a plugin or saving an appearance pack retries when a scanner briefly holds the folder. The desktop app's Settings > Display no longer shows an External terminal app picker whose only choice is None.

**Windows memory and installs.** On Windows, updates no longer fail for a long user profile folder name, a long TEMP path or a file path longer than 260 characters, uninstalling the desktop app no longer leaves KiroCrew.exe behind, and the desktop app starts even when one check of which program holds its port fails. A Windows computer close to its memory commit limit no longer stalls the gateway when a sub-agent starts, processes that a session left running count toward its memory ceiling, and Connect on the Connections page starts its shared sign-in helper again. A governance profile you made readable again takes effect within seconds, a trusted command keeps its auto-approval when a PowerShell profile exists but is not loaded, and uninstalling an app while keeping its data says which program to close when a file is held open.

**Windows files and paths.** On a Windows gateway the Files tab shows git status on its rows and the Changed view lists changed files, and installing an app from an external index no longer fails with Filename too long. When the Kiro Crew data folder is on a network share, its memory, knowledge library, snapshots and exports open for reading instead of failing. If you try to open a network or WSL path in the file panel, the panel explains why it cannot open the file and, for a WSL project, tells you to run Kiro Crew inside WSL.

**More Windows file fixes.** On Windows a file opens in one side panel tab however its path is written, so one tab's save no longer overwrites another's, and a Knowledge document open in Word or Excel is still read and indexed. A Task Runner `taskrunner.test_command` such as `["npm", "test"]` now starts on Windows, a long MCP tool result read from its overflow file has no stray carriage returns, and a finished workflow's message lists the files it wrote at a drive-letter path under Artifacts.

**Guides, Knowledge and the App Store.** When a page guide's step cannot find its control, the guide says so in one line and offers Open with the page or Settings tab the step is on, or only Cancel guide when you are already there. On the Knowledge page, the Sources list counts every item a source holds, and opening one source in a large library or a document that mentions a widely linked entity no longer waits on a scan of the whole library. The App Store's Discover tab gives every app on a registry of more than 200 apps its icon and details and keeps its icons loading after a stalled download, and Settings > Computer Use no longer flashes not set up as its install finishes.

**Knowledge page.** A folder source you pause during a scan stays paused until you press Resume, a document you uploaded no longer offers Sync or gets marked failed by one, and uploading a document the library already holds leaves its source Synced. An empty upload is refused instead of emptying the stored document of that name, uploading one name twice keeps only the newer copy, and duplicate cleanup no longer deletes an item you retitled, summarized, tagged or archived. On the Sources tab, Retry or Skip on a failed file updates the source's counts at once, and a source whose last page of items you delete or archive steps back to the last page that has items.

**App Store and app pages.** When the App Store catalog cannot be reached, the Updates tab says Couldn't check for updates with Retry, and in Manage app sources Add waits until your saved registries are read, so adding one can no longer erase the others. Right after you install an app its page asks you to Approve these permissions, the notice for a turned-off app opens that app's own page, and asking the guide how to uninstall an app finds it by its name. An app's issue list or Contributors section on a computer without gh or glab gives the install and sign-in line with a working Retry, and a former built-in app you now get from the App Store runs its own agent tools in its unattended runs without an approval card again.

**App goal loops.** An app's goal loop that meets an unreadable install record skips that one run instead of stopping for good.

**Built-in apps.** In Dev Fleet (off by default), a test pod starts only from a checkout you registered in `dev_fleet.repo_path` or `KIROCREW_DEVFLEET_REPO`, or the one Kiro Crew runs from, and a clean worktree whose pull request was squash-merged counts as shipped while one merged into a branch other than the default is no longer offered as safe to remove. In Auto-Improvement (off by default), a finding's detail shows that finding's own candidate and reads its votes, tests and history again once they are 30 seconds old, a Discuss button that cannot start says why, and Stop reads Stopping… until the run ends. In AWS Control (off by default), Usage & costs no longer shows last month's bill as This month early in a new month, and pressing Enter to confirm an input method conversion on its drive page no longer saves the unconverted text.

**Startup recovery.** A Knowledge source left Syncing by a gateway that was killed or lost power is reset at the next start, so Sync works again without removing the source. When the dashboard cannot load your installed apps at startup, it shows Startup modules could not load with a Retry button, instead of silently leaving parts of the apps out. After a gateway restart, an app's embedded chat keeps checking for up to two minutes while the gateway reopens its tab, instead of freezing on its stale notice.

**Slack and Shared Crew.** In Slack a long reasoning phase no longer uses up the thread's status budget, and a reply that carries a large picture no longer holds up your other chats while it uploads. In a Shared Crew, a chat page opened with nothing to return to no longer lands you in another person's session, and with the Shared Crew preview on, Settings > People still lists a teammate after a restart who wrote only in sessions others started. In a Shared Crew, an owner with neither a Kiro sign-in email nor a Tailscale name appears as Crew owner instead of the machine's host name, and with Fair admission on, a message you send from an open chat waits its turn without expiring as long as you keep the chat open.

**Bots, workers and runs.** A message you send to a Bot while its Kiro Agent session summarizes its context waits for the next turn instead of ending it with Compaction failed: canceled, a conductor whose sessions outnumber the `session_status` list sees its open workers first, `session_create` takes `include_lessons` or `include_memory` set to false for one worker, and when the gateway's answer to a `send_message` or an artifact save is lost, the agent is told the action may already have happened, so it does not repeat it just because the answer went missing. `workflow_result` returns a long run's whole result, a scheduled job whose reply the model refused shows only the fallback model's answer, and the spend chart on Settings > Overview > Usage shows a Bot's own chat and its workers as Bots. On the pi harness the tested release is pi-acp 0.0.35 with pi 1.6.1, and a Remote Crew whose machine was down keeps retrying on its own after a failed reconnect.

**Languages and notices.** German pages address you as du and call a chat turn Durchlauf, Hindi, Bengali and French pages use the informal form in the places that still used the formal one, and a finished Heartbeat task's notification title in the dashboard bell follows the dashboard language. The desktop app ships a third-party notices file listing its bundled Python packages and the native libraries they link, such as OpenSSL, SQLite and libffi, with their licenses, and the desktop app and platform wheels list the bundled KAS engine's Node.js runtime and npm packages the same way. The bell notes saying Bots now use the harness picked in Settings > Agent Harness, that Kiro Crew asked KAS to turn its telemetry off, that Kiro CLI now runs on Kiro Agent and that your copy of a built-in skill was set aside follow the dashboard language.

**More language fixes.** The bell notes saying a restart kept or dropped auto-approve, an auto-approve grant or a chat's Trust or Read mode follow the dashboard language, and so do a popped-out page's window title and the browser history label. A short pasted snippet with an explanation line in Hindi, Urdu or Arabic is no longer wrapped in a code block.

## [0.14.3] - 2026-12-06

In this hot patch for 0.14.2, sites that opened in the agent's browser on 0.13 and stopped on a blocked page on 0.14 open again. Amazon Ergo gets a working reasoning effort control and real numbers in the context meter. One MCP server that keeps failing to start no longer makes every agent on the machine start its servers one at a time.

### Notable fixes

**Browser sign-in.** When your edition's sign-in option is on under Settings > Browser and background sign-in cannot finish a site, the tab goes on to the sign-in page with the session your edition provides instead of stopping on a blocked page, and a site whose sign-in button posts a form to the sign-in host goes on too. Before that step, and when a page answers 401, the browser picks up your edition's renewed cookies, so an expired session is replaced. In editions that support it, a site whose identity provider needs a session the browser does not hold can still finish signing in, and opening the same site again or in another tab asks the background signer again.

**Browser navigation.** The browser tool's navigate waits 10 seconds for a page to answer instead of 5, so a page that loads a few seconds late is no longer reported as a failed navigate.

**Amazon Ergo.** Ergo 1.0 offers the composer's reasoning effort control, and the effort you pick reaches the model. An image you attach is not sent to Ergo, which reads text only, and the model is told the image was not attached. The context meter shows used, remaining and total tokens for Ergo's 1M token window.

**MCP servers.** One MCP server that keeps failing to start, or that answers its start with an error such as an expired sign-in, no longer cuts how many MCP servers start at once for every agent. The dashboard's "Under load: new agents start 1 at a time" notice no longer appears on an idle machine because of one such server.

## [0.14.2] - 2026-12-04

In this hot patch for 0.14.1, the agent's browser can finish signing in through its own session when background sign-in fails. On Kiro's agent engine, a chat no longer inherits an MCP server failure from an earlier chat. Restarting the gateway no longer moves every trusted chat to the top of the sidebar and marks it unread.

### Notable fixes

**Browser sign-in.** When your edition's sign-in option is on under Settings > Browser, Kiro's Chromium can sign in and reopen the page even if the page builds its own sign-in link or redirects to another host. If background sign-in fails, Kiro's Chromium tries its own session, and if neither attempt works, the tab names the site and says what to do. Settings > Browser no longer shows "0 cookies applied" under the sign-in choice when the provider signs you in to each site as it opens.

**Browser reliability.** If the browser disconnects during a send, the tab can reconnect and the disconnect no longer lands in the crash log. On Windows, a browser recording stops when its driver times out, along with every process the recording started.

**Chats and MCP servers.** On Kiro's agent engine, a later chat retries an MCP server on its next turn if an earlier chat with the same agent failed to start that server. A chat no longer says a server is still starting when it connected before you sent your message. Kiro Crew removes the numbered backups kiro-cli makes of Kiro Crew's own agent files, so tens of thousands of those backups no longer stop every MCP server from starting.

**Chat list and history.** A gateway restart no longer moves every trusted chat to the top of the sidebar and marks it unread. Deleting a chat also deletes its archived history, so a new chat under the same name does not show the old one's messages. The sidebar button for folder, conductor and flat views shows its name as soon as you hover over it or focus it with the keyboard.

**Agent chats.** On Kiro's agent engine, a chat whose agent file blocks every shell command names the file that holds the rule. A chat no longer opens with a hand-off notice for agents missing from its agent file. You can continue a sub-agent run whose folder is still on disk.

**Bots and the Board.** On Kiro Crew's own engine, a Bot's worker receives its agent's prompt once instead of twice. In a Bot's Approvals section, you can review and repair an agent file that was changed outside the editor. The Board panel keeps its current view when a worker chat opens.

**Desktop app and dashboard.** With `KIROCREW_BIND=0.0.0.0`, the desktop app signs in after a gateway restart instead of showing "Session expired". The security override card stays inside its pane and takes up at most half the window, so "Choose how to allow" and "Reject" stay visible. When a guide step's control is off screen, the guide's button names the page that holds the control, unless you are already there, in which case the guide offers only Cancel guide.

**Company SSO and Shared Crew.** The Company SSO sign-in form remembers a start URL and Region only after that sign-in succeeds, so a mistyped URL no longer refills the form on every visit. With Fair admission on, setting "Concurrent tasks, whole Crew" to 0 under Settings > People > Advanced removes the Crew-wide limit. On a smaller machine, a third message no longer expires in the queue just because two turns are already running.

**Discover and Spend.** Discover shows icons and details for every app, even in a long registry. Settings > Developer > Telemetry > Spend lists a Bot's own work under Bots.

**Shell commands and AWS access.** Kiro Crew no longer refuses a line of plain local file commands such as `cd`, `mkdir` and `ls` just because it holds a long value. If Kiro Crew does not provide AWS credentials on a host, the agent and the card explain that another access method may be available and ask how the host connects to AWS, instead of telling you to sign in.

**Scheduled scripts and Knowledge.** A cron job that runs a script can manage and close the sessions it opened. If an outage kept Knowledge from extracting anything from a file in a folder source, Knowledge reads that file once more.

## [0.14.1] - 2026-12-02

A hot patch for 0.14.0 that reduces chat startup timeouts, lowers the gateway's CPU use by default when it scores vectors, and stops a headless run from passing a step whose tool calls needed an approval it could not get.

### Notable fixes

**Chats and MCP servers.** A new chat on Kiro's agent engine discounts time spent asleep, waits longer while the MCP startup queue keeps moving, and starts a server marked `waitForReady` ahead of the agent's other servers wherever it is listed. The MCP gateway daemon no longer restarts in a loop, and a chat keeps Kiro Crew's own tools when the daemon does restart. On a host whose platform profile is enterprise, eligible external stdio MCP servers are shared between chats again instead of starting one copy per chat.

**Agents and Bots.** On Kiro's agent engine, an allow rule for kiro-cli's AWS tool no longer makes the rest of an agent's permission rules go unused: that rule alone is left out, and the session-start notice names it. That allow rule and the AWS tool's grant settings no longer stop you from copying the agent's abilities under Edit bot > Abilities > Add abilities.

**Gateway and runs.** On Linux machines with many cores, the gateway uses less CPU by default when it compares vectors, and an `OPENBLAS_NUM_THREADS` you set yourself still decides the pool size. A headless `kirocrew run` no longer passes a step when a tool call needed an approval it could not get, and exits 1 instead. With background session starts on (the default), switching agents in a chat with history can shorten the wait for your next reply.

**Browser.** On Windows, choosing Automatic under Settings > Browser > Which browser tries Edge before Kiro's Chromium when Chrome's policy allows debugging but Chrome refuses the connection, and skips Edge if its own policy blocks debugging. With the edition's sign in turned on under Settings > Browser, Kiro's Chromium can follow a console's redirect to another approved HTTPS site and, in editions that support it, sign in to an approved data service so the console can load its data on its next request. It can also warn the agent that a blocked sign-in request may keep part of the page from loading, or tell it to open an approved site directly before retrying the page.

**Claude Code harness and remote crews.** Claude Code chats show the browser live view card when the agent uses the browser and Show the live view in chat is on under Settings > Browser. When the connection to a remote crew reports that its machine is stopped, Kiro Crew tells you to start the machine and connect again, instead of pointing at `ssh_host`.

## [0.14.0] - 2026-11-24

Kiro Crew 0.14.0 makes everything you have said findable with Search all chats and Search this chat, adds a canvas to Artifacts, gives memory its own page in Settings, and lets Kiro Crew run with no dashboard at all, through a headless gateway and a Crew API that answers OpenAI style clients and keeps conversations. Slack now folds a message you send mid-reply into the running reply, can hand a whole channel to one Bot and keeps a live board of a code channel's helper agents, Remote Crew is on by default, an update of your own channel installs with one click, and MCP servers are shared across chats on their own. Kiro Agent runs on its built-in engine once you sign in, an agent can ask you for short-lived AWS access instead of guessing at profiles, and Google Antigravity joins the harnesses.

### Find it, sketch it, check it

- **Search all chats**: Cmd+Shift+F (Ctrl+Shift+F), or Search all chats in the sidebar's Sort and filter sessions menu, lists every message that matches across all your chats grouped by chat, and picking one opens that chat at that message, while Cmd+F (Ctrl+F) in a chat opens Search this chat, which searches that chat's whole history and, before you type, browses it by Date or by Images, Files, Links, Videos, PDFs, HTML, Widgets and Pinned, and `session.semantic_search` (off by default) lets session search also find a conversation you describe.
- **Canvas**: the Artifacts page gains New canvas, a whiteboard of shapes, stickies, connectors and text that saves as you go and that an agent can save too, which opens on its own full page with the board edge to edge, where Option+drag (Alt+drag) drags copies, Ctrl skips snapping, a text box fits its height to its text and a sticky comes from the dock or the S key, and on a desktop the page gains a side list whose Home shows what you made beside Recent output.
- **Prompt as sent**: the side panel's Context breakdown tab adds Prompt as sent under the selected turn, which shows the text that turn actually sent with credentials masked.

### Memory gets its own page

- **Settings > Memory**: memory moves out of Settings > Overview and the Developer memory graph onto its own page, with a Graph view, topic search and a store switcher, and its Audit tab, also on each Bot's memory page, lists every memory write that was made or refused with filters, a date range, the before and after values and the rule a refusal broke.
- **See what a session starts with**: More actions > Test recall shows the memory, lessons and provider facts a new session would start with and what a task you type would recall, while each experience in the main store shows a strength chip and a fade curve with the date newer memories outrank it, plus a Strength filter (Strong, Fading soon, Faded) and sort.
- **Tidy and repair**: ask a Bot to clean up its memory and it proposes deletes and edits of its memories and lessons on one card you tick and apply, `kirocrew memory forget --file <path>` forgets a list of keys after one confirmation, `kirocrew memory restore --store <bot store> --merge-from <memory.db>` adds back only the rows a Bot's store is missing (a dry run until `--apply`), and the relevance rule is on by default so short shared words no longer pull unrelated findings into a new session (`memory.relevance_rule` set to `off` brings back the old behavior).

### Memory you can feed and guard

- **Feed it and guard it**: `kirocrew memory import-text <file>` lists the facts in a text file that memory does not hold yet and saves the ones you confirm (`--store` picks a named store), and `memory.fact_origin_gate` can stop facts about you from being learned from turns no person sent.
- **Cleaner by default**: consolidation now keeps the state of ongoing work out of stored facts, folds near-duplicate rules out of the rules a session starts with and puts the rules you saved first, while setting `memory.kind_routing`, `memory.lesson_fold` or `memory.rule_authority_order` to `off` brings back the old behavior.
- **Kept to one agent**: a custom agent spec can set `includeCrossSessionContext: false` to keep stored memory, lessons and snippets from your other chats out of that agent's sessions, and `agent.subagent_memory` set to `withhold` (default `full`, no dashboard switch) gives sub-agents, workflow agent steps and task steps no stored memory and tells them to recall what they need.

### Kiro Crew without a dashboard

- **Headless gateway and Crew API**: `kirocrew gateway --headless` (or `kirocrew service install --headless`) starts the gateway with the Crew API and no dashboard, an OpenAI client given a credential from `kirocrew token --bearer` runs a turn through `POST /v1/responses`, streamed when it asks, and reads a finished turn back for 30 days with `GET /v1/responses/{id}`, the Crew API's owner routes list and answer waiting tool approvals, and `dashboard.entry_port` (off by default, takes effect after a restart) serves the Crew API alone on a second loopback port for a reverse proxy on the same computer.
- **Conversations**: the Crew API keeps several turns together through `POST /v1/conversations`, a `conversation` or `previous_response_id` on `POST /v1/responses`, lets the owner list, read, update and delete conversations, and serves one conversation's events to the owner with `GET /v1/crew/events`.
- **Unattended chats**: `kirocrew chat --headless` runs one chat on the local gateway with `--mode conductor`, `--approval-mode trust`, `--until-done`, `--timeout` (6 hours unless you set it, `0` for no limit), `--budget` and `--json` and exits with a distinct code for each outcome, while `kirocrew chat --continue` reopens the latest terminal chat in the current folder, `--list` and `--resume <id>` reach your recent terminal chats from any folder, and `--or-new` starts a new chat when there is nothing to reopen.

### From the terminal

- **Read it from the terminal**: `kirocrew usage` prints your credit spend per day or `--by model`, `agent`, `channel` or `session`, `kirocrew cron history <job-id>` lists a job's past runs, `kirocrew mcp reload <server>` recycles one MCP server, `kirocrew artifact show SLUG --docx FILE` or `--xlsx FILE` writes an artifact to a Word file or its tables to a spreadsheet (an artifact page's More menu also adds Download as .docx), `kirocrew kas whoami` prints the profile ARN the vault holds, and `kirocrew logout --link <link>` signs out one dashboard link and the sessions it opened while every other session stays signed in.
- **Pick up after a stop**: after an update the chats the stop before it cut resume on their own once the new version boots, within 30 minutes of the stop, `kirocrew resume` now resumes cut Bot threads too and waits up to 15 seconds for a slow gateway, and `kirocrew agent create` and `kirocrew agent update` take `--backend <id>` to pin a Bot's harness.
- **Sign in with a key**: `agent.kas_api_key_sign_in` (off by default, no dashboard switch) lets Kiro Agent's built-in engine sign in with KIRO_API_KEY on a host with no Kiro Crew sign-in, such as a CI machine, and Settings > Kiro account, the credit counter and /usage say when it runs on the key or ignores it and show that key's account credits, and the model picker lists that account's models.

### Slack: steer and hand off

- **Steer by default**: a Slack message you send while a reply runs is now folded into that reply, with a hook arrow reaction, while `!queue <msg>` answers it after the reply, `!steer <msg>` forces a steer and `messaging.queue_mode` set to `queue` restores queueing, and a top level message ending with :thread: or 🧵 gets no reply so you can name a topic and talk in its thread.
- **A channel for one Bot**: `!channel bot <name>` lets one Bot answer every thread of a channel in its own chat and `!channel conductor on` does the same with one Conductor chat (with `slack.thread_conductor` on), and the owner's `!bot <name>` in a thread joins that thread to the Bot's open dashboard chat until `!bot off`, keeping a thread session of its own only when that Bot has no chat open.
- **Conductor threads and trust**: with `slack.thread_conductor` set to true (off by default, no dashboard switch yet), `!conductor` in your DM with the app or a private channel thread turns that thread into a Conductor thread that hands work to helper agents, with their approval cards, Stop and a resume after a restart in the thread, Always use conductor mode under Behavior in Settings > Messaging Channels > Slack starts every new thread as one wherever `!conductor` works for you, a channel whose app has the `canvases:write` scope keeps all its Conductor threads' work on one Conductor work board canvas tab, and in an ordinary Slack thread, outside code channels and Conductor threads, `!trust` lets its tools run without asking until `!trust off` or a gateway restart.

### Slack code channels

- **A board for helper agents**: with Code channels on, a code channel whose agent starts helper agents keeps a pinned work board with each helper's state, pull request, CI and wrap-up, a Workers tab with Stop and tabs for its newest two open pull requests, and a context bar with Stop and a Create PR button, while comments on its Plan canvas reach the agent as feedback and asking the agent to show the diff opens it in the channel's Code tab.
- **Choose who runs it**: Always use conductor mode (off by default) in Settings > Messaging Channels > Slack starts every new code channel in conductor mode while other code channels run your default agent, turning on Code channels there also turns on Let code channels start helper agents, and Stop or `!stop` in a code channel stops its helpers too.

### Slack setup and sharing

- **Set up in place**: Settings > Messaging Channels > Slack adds a Setup wizard with links into Slack and Claim in Slack, which makes you the Slack owner once you message the bot and confirm on the page, and the Slack card on Settings > Connections offers Create the Slack app and Copy manifest.
- **Share the bot**: Share Slack access (off by default) lets people you add by Slack email or profile link use the Crew's Slack bot as you, run `!bot` and `!conductor`, `!trust` their own turns, put a channel on a Bot with `!channel agent <Bot>` and write in and `!stop` a Conductor thread, while their Trust press covers only their own messages in that thread, a Tracked channels editor adds and removes tracked channels, and `!bot <name>` as a thread's first message runs that thread as a Bot until `!bot off`.
- **Out of your session list**: conversations that start in Slack now stay out of the dashboard session list unless you turn on Show Slack conversations in the session list, which files them in a Slack folder, and they keep working in Slack, History and search either way.

### Remote Crews, on by default

- **Nothing to turn on**: Remote Crew is now on by default, so Settings > Remote Crew adds and connects a crew straight away while no tunnel opens until you connect one, the header Crew switcher shows Local and the crew on screen as tabs and lists SSH, SSM, Fargate and relay Crews under one Remote Crews heading with Add remote crew and Settings at the end, and in the desktop app a relay Crew opens as a tab in the main window.
- **The relay with no setup**: the Remote Crews you can open through the Kiro relay appear once you sign in to Kiro, a Crew on a personal Kiro sign-in hosts through the relay by default and starts as soon as you sign in, and `kirocrew remote-control on` needs no relay settings first.
- **Launch and keep**: the launch form takes a Custom instance type and shows an approximate price for each size, a crew for another harness can Skip for now on the Kiro sign-in, an SSM crew can name `asg:<group>` or `param:<name>` so it follows a replaced instance, and Crews kept loaded sets how many Remote Crews stay loaded at once.

### Updates that install themselves

- **One click on your channel**: on a managed install the owner's Update in Settings > About, the update dialog, What's new or the update pill installs a newer release of the same channel at once and then offers Restart, with no host approval step, while a channel switch, an unofficial source or a policy managed install still shows the one command to run on the host.
- **Know what it waits on**: a Remote Crew update waiting for a busy crew lists the chats and scheduled jobs it waits on in its row in Settings > Remote Crew, and an update installed by `kirocrew update` or a re-run installer shows as ready to restart.
- **Quiet them apart**: Settings > Notifications > Sources gains Kiro Crew updates, so update notices can be muted without muting agent notes, and a Windows desktop install whose gateway runs with no window, for example over SSH, now finds and applies updates through `kirocrew update` or the update dialog at the next restart or stop.

### AWS and other access you grant

- **AWS after a yes**: an agent in a chat whose AWS files are hidden can ask for AWS access, and once you answer Yes on the chat's approval card for the account and role shown, the `aws` commands of every chat that asks for that account and role get short-lived credentials until Kiro Crew restarts (not for scheduled runs, governed hosts or Windows), while every chat gets a note on which AWS access works at its sandbox tier instead of guessing `--profile` names.
- **Credentials stay put**: three built-in rules in Settings > Security > Denied Commands refuse `aws configure export-credentials`, `aws configure get` of a secret key or session token, and `ada credentials print`, and gateway AWS keys no longer reach agents.
- **Your SSH keys, by consent**: Settings > Security gains an SSH agent card whose Allow SSH agent lets sessions use your SSH keys for git over SSH and commit signing, and Stop allowing SSH agent takes it back.

### Discord, Telegram and schedules

- **Discord**: a streaming reply carries a Stop button, every slash command answers only the person who ran it and `/agent`, `/model`, `/sessions` and `/bot` suggest matches as you type, approval prompts show the tool, its MCP server, its purpose and its input, `!bot` in your DM talks to a Bot in its own thread, `!temporary` and `!incognito` work as they do in Slack, adding a forum channel's ID to `allowed_channel_ids` answers every post an allowed user opens there, and Settings > Messaging Channels > Discord warns, with a link to the bot's page in the Discord Developer Portal, when its Message Content intent is off.
- **Results where you want them**: the Schedule page's job form adds Telegram destination, which sends a job's results and failure alerts to your Telegram private chat or one of its topics, Start each run in a new chat gives an agent job a fresh chat every run, filed in the Chat folder you pick, and Reopen the chat tab empty after you close it is on the job form and on `kirocrew cron add` and `cron update` as `--on-tab-close resume|fresh`.
- **Schedules that explain themselves**: `kirocrew cron list` marks a job that is running with its start time, `kirocrew cron add --at` takes a time with a zone offset, a script job can call a remote MCP server declared by URL, and a job that pauses itself after repeated failures rings the bell with the last error and how to resume.

### The agent's browser and desktop

- **A browser per chat**: Settings > Browser > Browser isolation adds Isolated browser per chat, which gives each chat its own cookies and sign-ins, so two chats can be signed in to different accounts of one site, and `browser.run.max_ops`, `browser.run.max_repeats` and `browser.run.max_minutes` (all off by default) stop a chat's browser run after a number of steps, a run of identical steps or a number of minutes and tell the agent to try something else or say where it got to.
- **More it can do**: the agent's browser can read a page's full text, fill fields, paste rich text and tables, upload files and whole folders, act in a popup or sign-in window a page opens, and switch a page to light or dark or resize it, while a browser approval card's Trust menu can trust reading, or reading, clicking, typing and uploading, on one site for the session, and the page scripts it runs skip the card when the chat trusts all tools, YOLO is on, or the site has that wider grant, and while you take over a chat's live browser card a masked password box shows its focus ring, a caret and one dot per character you type.
- **Computer Use on cua-driver**: the Set up Computer Use dialog in Settings > Computer Use can download the open-source cua-driver as a checked release, which is the default on Linux X11 and runs on Windows only when the owner picks the upstream driver, while macOS keeps its built-in driver.

### Harnesses and your Kiro account

- **The built-in engine by default**: in the desktop app, wheel and container image, Kiro Agent now runs on Kiro Crew's built-in engine once Kiro Crew's own sign-in works, Settings > Agent Harness > Engine switches between it and Kiro CLI, Kiro Agent is tagged Recommended there, first run asks how you want to start, with Continue with Kiro, which signs you in on the spot, or Bring your harness, which starts on a harness you already saved and says what you miss without a Kiro sign-in, and Linux hosts with an older glibc, such as Amazon Linux 2, get an engine built for them.
- **Your Kiro account in one place**: sign-in, sign-out and switching accounts move to Settings > Kiro account, whose card shows the sign-in choices in place and a What your Kiro account unlocks card, the rail's Settings row now reads Account & Settings, a chat offers Sign in to Kiro above the message box before a send fails and Resume once you have signed in, and on Kiro Agent the model picker leaves out the models your Kiro account hides, which Settings > Chat lists locked with Manage Kiro models.
- **More harnesses**: Google Antigravity joins Settings > Agent Harness (Antigravity ACP release 1.4.4 only), DeepSeek Harness gains a Provider key field that saves your DeepSeek key to Settings > Secrets, a Bot can run its chats and workers on Pi, a task sub-agent on opencode shows as its own card, and a harness this host cannot sandbox shows as unavailable instead of failing every later session.

### Skills and workflows

- **Skills that compare and find**: the built-in best-of-n skill runs one coding task on several models and, in a dashboard chat, shows the attempts on one comparison card, a built-in find-sources skill finds web sources for the library, and `/workflow ci-red-triage <pr>` is the first built-in workflow, sorting a pull request's red checks and naming the next step.
- **Your organization's skills**: with a Kiro sign-in, the Customize page's Skills tab lists your organization's and account's cloud skills read-only under Organization and Your account, and Kiro Agent chats keep them in scope.

### Bots

- **Copy and carry over**: a Bot's Profile card adds Make a copy, which lets you pick the rules, goals, schedules and skills the copy keeps, Advanced settings in the New bot dialog can take over the kept memory of a deleted Bot, and importing a Bot now brings its built-in dashboard.
- **Their chats in your list**: a Bot's sessions now appear in your Sessions list in the Bot's folder until you turn off Show <name> in my Sessions at the top of its Sessions tab, Settings > Chat > Sessions adds Show all bots in my Sessions, a Bot page's side panel gains a Sessions tab where its sessions open to read and type in, and the Bots page gains Bots on your other crews, which lists the Bots of each Remote Crew you have open.
- **Hours, workers and limits**: Only between on a Bot's Schedules tab keeps its Heartbeat to active hours, Summarize old messages at on its Profile card sets its own auto-compact threshold, Workers can conduct on its Profile card (off by default) lets its workers split a task into tracked items for more of its workers, a limit it carried over from another agent now holds only the calls that limit names and is listed under Asks you first with Stop asking for these, and a Bot hears at once when you apply or decline one of its cards.

### Conductors and their workers

- **Worker skills and tools**: a conductor can name which skills may trigger in a worker it dispatches, a conductor, team lead or Bot checks which MCP servers its worker will have before saying it has no tool for a job, and a conductor's patrol leaves items that wait on a person to you and asks you instead of answering them itself.
- **Links and limits**: on the Bots page a Bot's Dashboard tab opens links to saved artifacts and workspace files in the side panel, a Bot's worker limit now counts every session its workers open as the Bot at any depth, a conductor mode chat's side panel shows the Board and no Dashboard tab, and closing a conductor mode chat or a Bot thread with open workers first asks Close this session and its N workers?
- **New chat links**: a new chat link `/chat?new=1&prefill=...` can add `&bot=<name>` to open it on one of your Bots or `&conductor=1` to open it in conductor mode, with nothing sent until you press send.

### Chat and the composer

- **Stash a draft**: Cmd+S (Ctrl+S) in the composer, or Stash draft in its + menu, sets the draft and its attached files and images aside on a stash of up to 10 for that chat, and the same keys on an empty composer bring it back, or list the stash newest first to pick from when it holds more than one.
- **Fork and queue**: a reply's More menu adds Fork as incognito and Fork as temporary, a sidebar row's menu adds Fork chat, Settings > Chat > Sessions > Pin forks of pinned sessions decides whether a fork keeps its pin, and a queue of two or more messages gains Discard all.
- **Small things that add up**: a code block's Wrap lines now applies to every code block and is remembered, a run of identical failure notices folds into one card with a count, a quote in a sent message renders as markdown and can jump to the reply it came from, right-clicking a link to a local file opens the same menu as a path chip, Optimize prompt moves into the composer's + menu with its own Optimize Prompt Model and Optimize Prompt Effort under Settings > Chat > Composer, the effort chip names the level that actually runs when the model does not offer yours, dragging a session onto a Split View pane shows it there, a selected passage of a Side Chat reply offers Quote, and the composer takes `.eml`, `.msg`, `.htm` and `.tgz` files.

### Sidebar and side panel

- **Folders**: Settings > Chat > Sessions adds Hide Empty Folders and Apply folder suggestions automatically, a folder tab in the side panel gains Back and Forward and the Files tab's row menu with Download and Add to chat, and each folder in a side panel file's path opens that folder.
- **Rows**: the Sort and filter sessions menu adds In progress, then newest, which keeps chats with a running turn on top, a paused Pinned chip lets the other status chips narrow pinned rows, a session's actions menu adds Don't show PR and Issue chips on this session, Settings > Display > Sidebar Colors > Session Cards adds Show linked items expanded on session cards, Settings > Chat > Sessions adds Show Agent Name on Session Cards (on by default) and Title-Only Session Cards (off by default), which shows each session card as its title with one mark for a card that needs you or is working, a Bot row in the sidebar's Bots group gains a menu with Profile and Remove from the sidebar, and with the Unread filter on the chat you have open stays listed.
- **Side panel and briefs**: Settings > Chat > Side panel adds Swipe to Open and Close Side Panel and Auto-Open Board in Side Panel, the Issues panel gains a Fields tab for a Jira issue's custom fields (`dashboard.jira_auth` entries take `custom_fields`), and Settings > Chat > Sessions adds Since you left briefs, which turns off the brief posted when you come back to a conductor chat or Bot thread.

### Display, voice and notifications

- **Display**: Settings > Display gains a Scheduled mode that switches between light and dark at two times you pick or at sunrise and sunset from a latitude and longitude you type, Settings > Display > View adds Minimize to tray (desktop app, where a tray exists), Touch screen layout, Reverse trackpad swipe, Show Discover in the sidebar and, in the installed web app, Reopen where I left off, and Settings > Display > Terminal adds Ctrl+C and Ctrl+V copy and paste, while the docked terminal's header gains Fullscreen and its More actions menu Copy all output.
- **Voice**: a mute button on the recording strip, or Alt+Shift+Q (Ctrl+Shift+M on macOS), keeps a pause out of a dictation, the dictation panel shows a live waveform under the message box, Settings > Voice > Start dictation by holding the message box (off by default) dictates while you hold the composer's text box, the Read aloud bar gains a Speed choice, and the Speech-to-Text and Text-to-Speech Language pickers offer Hindi.
- **Notifications and schedules**: Settings > Notifications > Sound adds Play sounds only during set hours, which keeps notifications silent outside the hours you set for each weekday, the tight and critical host memory notes carry a Reduce memory use button, and on the Schedule page a job waiting out its random start delay reads Waiting with Cancel this run, and several checked jobs take Actions > Set Telegram destination at once.

### The desktop app

- **Text size**: the View menu gains Content Text Size: Small, Medium and Large, which resizes page, panel and Settings text in every open window and is remembered, while message text keeps Message Font Size and the terminal keeps its own size.
- **Bring it back from anywhere**: Settings > Shortcuts > Desktop app records the system-wide shortcut that shows or focuses the Kiro Crew window, with Record and Clear, and new keys work without restarting the app.
- **Closing is not quitting**: the first time the close button hides the window, a notification says Kiro Crew is still running and how to quit, and the tray's quit item reads Quit Kiro Crew and Stop Background Sessions while background sessions would stop with it.

### MCP servers, connections and secrets

- **Customize > MCP Servers**: each row gains Test to check that one server, the list gains All off, Kiro Crew's own servers are marked Built into Kiro Crew and can no longer be uninstalled, and a server that stopped being probed after repeated failures shows Quarantined with Retry server.
- **Changes you approve**: an agent now asks to add, change or remove an MCP server on a card you apply, with a Restart open chats to use it option, instead of writing the server files itself, typing `/mcp add` or `/mcp remove` in a dashboard chat raises the same card prefilled, a chat started in a folder whose own MCP file names a server you have not approved there asks on a card before starting it, and a custom agent that can use tool search also gets the MCP servers of every enabled app.
- **Sign-ins and secrets**: Settings > Connections adds Remember MCP sign-ins across sessions for Kiro Agent chats, the sign-in-needed notice in a chat gains a Sign in to <name> button per server, removing or repointing a server you added revokes its saved sign-in, and the redesigned Secrets vault is now on for everyone with no Feature Previews switch.

### Shared MCP servers

- **Shared on their own**: Share MCP Backends (`mcp_gateway.enabled`) is now on by default, so every stdio server you have not turned off is shared across chats at gateway start with no approval card, folder question or trust checkbox, while turning a server or the switch off keeps it per chat and an install that already had sharing off keeps it off.
- **Each chat's own folder**: a shared MCP server works in each chat's folder, so relative folder arguments point into the calling chat's folder, roots lists every attached chat's folder and a browser server gives each chat its own tab (not with Shared Crew on), and when sharing fails the chat keeps working on its own connection.
- **Faster starts**: MCP servers on current SDKs serve a second chat, a large server list starts faster so the first prompt keeps its tools, a slow first start gets 90 seconds, and on Kiro Agent an agent's own MCP servers start once per session instead of twice.

### Apps

- **Apps that update on their own**: Notes, Code Review Sage, Agent Worlds, Ops Mission Control, Meetings and PPTX Maker now ship from their own repositories and update apart from Kiro Crew, keeping your data, grants and crons, and an app that moved out can pop out from its old route again, with its pop-out button back on its rail row.
- **What an app may do**: an installed app's detail page gains Browsing sites, where you add, remove or turn off the sites its agent may use in your browser, and the App Store can read a private GitHub registry through this computer's `gh` sign-in.
- **For app builders**: an app can serve Crew's memory as a memory provider (`memory.provider.mode`), call the Kiro operations you approve through `permissions.kiroOperations`, open a chat it declared through `permissions.chatLaunch`, run a startup module on every dashboard load once you approve it with `kirocrew app startup <name>`, read ServiceNow issues once the owner stores its key in Settings > Secrets, and draw its own logo while it loads.

### Lighter and faster

The dashboard's first load is smaller because math rendering, the terminal, the Lottie player and the full icon set load only when needed, a long session opens faster because the rows above the visible area mount over the next few frames, and switching chats no longer redraws the whole sidebar or the app shell. Search this chat answers in milliseconds after the first search with counts that cover the whole chat, repeat session listings read a small part of the log, and the Schedule page, a conductor's Board and a Bot's Abilities pane load quickly with hundreds of jobs, items or skills. Gateway start is faster on a large data home, registers each app once and no longer waits for an unreachable `skills.extra_paths` share before the dashboard opens, a Claude Code chat keeps its prompt cache for an hour between turns (`session.claude_prompt_cache_ttl`, `1h` by default), a session starts faster on a host with many custom agents, apps or skills, and a Bot's conductor chat stops re-sending its whole briefing after a notes edit or a cancelled turn.

### Lighter on the host

A conductor mode chat on Claude Code runs its lead, conductor and workers in one shared Claude process, a sub-agent on its own model shares its parent's process on Kiro Agent and Codex, sub-agents of a KAS chat and agent steps of a workflow started from one run on the chat's own engine process, chats share one cron server process, and each chat's helper servers no longer load the whole core server. The gateway keeps one copy of the tool catalogs a KAS engine keeps resending, idle chat windows release their older rows, a chat nobody has open, such as a worker or a scheduled run, no longer keeps every row it delivered, and on a host with no cgroup scope agent runtimes run at a lower CPU priority so the gateway stays responsive. At critically low memory on Linux, Kiro Crew now stops the largest test or shell tool tree and says so in its chat instead of letting the host thrash (`agent.resource_critical_gb` set to 0 turns this off), the memory search model on Linux gives back its memory after two minutes unused, and a conductor wakes when memory or disk keeps getting worse.

### Previews you can turn on in Settings > Developer > Feature Previews (Preview)

- **KAS sub-agents**: in a KAS chat the default agent hands quick tasks to the engine's built-in helper, now in every KAS chat including a Bot's chats, scheduled runs and channel chats, or, in your own dashboard chat, to up to 8 of your own agents inside its turn, held to the chat agent's rules and stopped with the turn, and a turn's sub-agents show as one live batch card with how many finished, how long they took and the turn's credits.
- **Conductor previews**: with Worker status under the reply a conductor's latest finished reply counts the workers that need you, have stalled, are running or are waiting and opens Workers in the side panel, with Quick worker check before a hard choice the Board follows a worker discussion round by round and its card takes multi-line fields and pictures, and with Remote dispatch a conductor lists each connected crew's version, load, tags and logins, places an item only on a crew that has the logins and tags it needs, and can move an item off a crew that cannot do it.
- **Apps, phones, Shared Crew and managed machines**: App browser access lets an app you approve show, read and operate the browser of its own chats and run fixed clicks it declares, such as Skip ad, once you approve them under Automatic clicks in your browser on its page, App tools in bot chats lets an app you allow add its tools to the chats of the Bots you tick on its page, Phone widgets lets Bots send phone widgets, Kiro Managed Environments, shown only on installs set up for it, adds Kiro managed machines to Add Crew in Settings > Remote Crew, and with Shared Crew on a teammate can use Bots, Bot Dashboards, apps and settings like the owner while the Terminal and who can reach the Crew stay the owner's.

### Notable fixes

**Chat and composer.** Opening a chat while its reply streams shows the whole reply, chat keeps the row you are reading in place when the window width changes, Safari included, and a chat pane or Bot DM that missed its reply, for example after a phone locked or the connection dropped, reads its transcript again when it comes back. On a phone Return adds a new line in every message box, artifact links in cards and your own messages open in the side panel, and with collapse all on a turn's final reply stays in view instead of folding under its steps. When opening a chat fails the chat you were on stays on screen with a notice and Retry, a session you resume from Older Sessions stays on screen when a closed session's link loads late, two tabs on one conversation share its agent, workspace and settings instead of undoing each other, and your saved preferences are sent again after a compaction.

**Sending and stopping.** Stop now cancels a send still waiting on the network and ends a turn that keeps running after its provider turn finished, pressing send while a pasted image uploads no longer stops the running turn, and the next prompt after a stopped first turn no longer carries the stopped request twice. A message whose send was never confirmed comes back in the composer after a reload or a tab crash unless the chat has since shown it was delivered, a chat says so when the model sends nothing back for a minute, a turn the idle sweep cleared is marked failed instead of waiting with no reply, and a refused edit and resend says why instead of vanishing. "No assistant response was recorded" placeholders no longer show as replies, previews, unread badges or channel replies, and a script cron's message no longer renames a chat or counts as you for memory.

**Search and code blocks.** Search all chats matches on the same redacted text it shows, treats composed and decomposed accented and kana text alike and no longer cuts an excerpt in the middle of a flag emoji, pressing Escape to cancel an input method composition no longer closes the search, and Search this chat's Show earlier messages stays on the transcript it started from. Code blocks keep their blank lines in dashboard replies and on iMessage, WeChat, WhatsApp, Discord and Telegram, code blocks in your own sent messages no longer offer an Edit pencil that never changed what you sent, and a browser screenshot or Telegram picture whose path holds a space or a parenthesis now shows. With site data blocked in the browser, collapsed pastes, the shortcuts list, the Projects page, the message box's resize handle and the file views work again.

**Shared Crew.** On a Shared Crew a teammate's message sent mid-reply or a steer typed into a worker is drawn with their name, a message you send from a crew chat window or under another of your ids is shown as your own, and an approval card's Raised by and a saved lesson name the person whose turn is running. A teammate's Settings > Kiro account and Credits card say the Crew runs on that Kiro account for everyone, the sidebar avatar shows the teammate's own initials instead of the host's, and each message tells the agent that a remembered name, email or role may belong to someone else.

**Approvals and steering.** An approval that expires with nobody answering is no longer recorded as your rejection, a steer one session sends to another in mid-turn arrives at that turn's next tool step instead of waiting for the turn to end, and a nested sub-agent's approval prompts appear in the chat its spawn tree started from. A YOLO grant or a chat's Trust now survives a restart, update or reboot and ends only when you stop the gateway yourself, and Allow on the Claude Code adapter no longer fails.

**Bots.** A Bot closes finished one-off worker sessions instead of leaving them as Waiting, stays idle after you press Stop in its chat until your next message, and a quiet patrol or Heartbeat wake ends with one short line or nothing. A Bot whose agent was removed shows Agent missing on the Bots page with a way back or Delete bot in its thread, the bot editor's General section shows a Bot's Triggers so you can change them after it is created, and Add abilities takes an agent that sets one tool under two names, merging them and keeping the stricter settings. A Bot whose folder hangs no longer stalls the rest of the gateway.

**Conductors.** A conductor is woken once per item and reason instead of over and over, is woken again when a worker it sent one more fix reports done, and its patrol ends by itself once its last item closes. The Board shows the last board after you have been away instead of "No goal recorded yet", an accepted milestone whose session is working again reads as In progress, and a worker prompt Kiro Crew answered by a rule, the approval mode or an expiry is logged as answered by the host instead of by you. A conductor whose chat began in a channel thread keeps its reports there short, and a goal of one item takes a shorter path to close.

**MCP servers.** Changes on the MCP Servers page and edits made outside the dashboard reach chats at their next message, rows no longer stay Unknown or Failing after the cause is fixed, a server you signed in to through Kiro Crew reads Signed in instead of Sign-in required, failures say what to do, such as a missing Node.js, and a server switched off stays off for a new session. Switching off a server added under a package name, such as Playwright, now stops it instead of leaving a second copy running, turning one tool of a server on or off takes effect without mounting the server twice, and a server renamed or removed in your Kiro MCP settings also leaves Kiro Crew's agent specs. Servers built on the Python SDK 2.x work through the MCP gateway, a server an app provides shows From the app, and a tool call running when the gateway restarts reconnects instead of failing.

**MCP servers in chats.** A sub-agent no longer waits on an MCP server its parent gave up on, cron, workflow and Heartbeat runs no longer wait 30 seconds for a server Kiro Agent dropped, and a KAS chat opens a new MCP session when a remote server forgets an expired one. Kiro Crew's own servers now load for a custom agent on Claude Code and Codex, a tool an agent spec excludes from one of them is removed on every harness, and Kiro CLI, Kiro Agent, Codex, Claude Code, opencode and Pi chats name a server that was left out of the session or whose command is missing. The agent is told when a server is held back because its environment uses a `secret://` reference instead of being told it is off, and a project server whose name is too long for an approval card gets a notice asking you to shorten it.

**Kiro Agent (KAS).** On KAS a remote MCP server reaches its URL, a local server whose process exited is restarted at the next turn, picking Auto as the model works, and a chat whose MCP servers connect slowly still starts on the model and effort you chose. A KAS chat keeps its saved model list and pinned model after a gateway restart, a conductor's prompt and a Bot's always-on steering files reach the model once instead of twice, and an MCP server you signed in to no longer asks again when several chats refresh its sign-in at once. With only Kiro Crew's own sign-in, regenerate, edit and resend and rewind now run instead of asking you to sign in to Kiro CLI, a sub-agent's approval card shows that sub-agent's task, and a server a company build adds to your custom agents now reaches a KAS chat even when the agent's own wildcard grant covers it, asking before each of its calls.

**Kiro Agent and your organization.** On a Kiro account governed by an organization MCP registry, or with `agent.mcp_registry_mode` set, Kiro Agent chats, task runs, workflow steps and new conversations keep Kiro Crew's own tools, and a chat that started without them says why. With Kiro CLI 3.7 or later, a KAS chat whose organization requires Kiro's sandbox for MCP servers starts with Kiro Crew's own tools when that sandbox is not running instead of failing to start.

**Codex and Claude Code.** A fresh Codex conversation starts a new Codex process with Kiro Crew's tools and your MCP servers on its first turn, a reopened Codex chat waits for its MCP servers as a new one does, a Bot's worker on Codex starts only the MCP servers it was granted, and a command approval whose script needs mixed quoting, such as a heredoc, now shows its card instead of being silently cancelled. A Claude Code chat whose process died between turns recovers on the next message, a reply Claude Code sends on its own no longer waits for your next message, a sub-agent on Claude Code gets only the MCP servers its agent grants, and Claude Code's own tools that schedule or delete work for later now ask through Kiro Crew's approval. Sub-agents on Codex no longer leave MCP server processes behind, and after a Codex account change the model picker drops the models it no longer offers after the first Codex chat.

**Other harnesses.** opencode 1.x sessions no longer hang on opencode's own task tool, file edit chips now appear for edits made on opencode, pi, Claude, Copilot and DeepSeek, Crew steering loads in OpenCode and Pi chats, and Strands installs the libraries its model provider needs. On Pi an ordinary chat gets Kiro Crew's own core and cron tools, its first turn waits up to 8 seconds for Kiro Crew's slower MCP servers, and a Bot's worker runs only the MCP servers the Bot granted. A sub-agent pinned to a model your account is not served fails with model_unavailable instead of answering on the default model, a Kiro Agent sub-agent can be continued again, and a Bot on Kiro Agent reads the workspace AGENTS.md and steering files once instead of twice.

**Slack.** A Slack reply with an unclosed bracket no longer stops mid-sentence, a long reply split into two posts no longer cuts an emoji in half, a reply that streams past ten minutes, in Slack or from a dashboard chat mirrored to a linked thread, continues in a new message instead of being cut off, option markers no longer show as raw text while a reply streams, and a message you send while a reply is written splits the reply where it landed. Markdown tables show as Slack tables in streamed replies, in replies the bot rereads and in dashboard replies mirrored to a linked thread, which now also send the pictures the agent made, and one refused tool call no longer turns a reply's whole tool plan red, whose title then says how many of its tool calls succeeded. Slack replies name a Bot by its display name, a bot token without `files:read` gets an error naming that scope instead of a saved sign-in page, a buried Conductor thread board moves back to the end of its thread within about a minute, and `!allowlist` and `/<command> @user` are removed, with refusals that name the next step.

**Other channels.** Teams, WakaTime and WeChat work through an HTTP proxy, Discord, Webex and WeCom honour NO_PROXY and the system proxy settings, connection sign-ins and Tailscale work through an HTTPS proxy, and web push reaches iOS devices. Approval prompts on Slack DM, Teams, Webex, WhatsApp, Telegram and Discord name the MCP server a call goes to, WhatsApp prompts show the call's arguments, tapping an option button the agent offered sends it word for word on every channel, and on Telegram, Teams and Webex only the channel owner can change /yolo or answer an approval. Teams and Webex pictures stay visible in the dashboard's copy of a conversation, WhatsApp allowed numbers typed with +, spaces or dashes survive a save, a new Discord bot token reconnects the bot with no restart, the Telegram /agent picker names a Bot by its display name, and files the agent sends arrive in WeChat, as a picture for an image up to 10 MB, as do dashboard turns on a chat started there unless its replies are paused.

**Schedules.** Schedule > Executions lists all of a job's runs, changing only a job's channel makes the next run post to the new channel, a job's tab you filed in a folder comes back to that folder on the next run, and triggering a one-shot job that already ran says so instead of "Job not found". A command job that exits cleanly delivers its output to the bell and its channel, a job that runs several agents in a row delivers its last agent's result, a one-shot job cut by a hard gateway exit is paused instead of running twice, and asking the agent to remind you of something delivers the reminder as written instead of having the agent act on it. A run in which every tool call was refused, or whose calls a refused hook policy lost, is recorded as an error that names them, one whose refused call was retried and succeeded is not, one stopped by its time limit while a call waited for approval says so, and a TZ value that is not a zone name no longer hides the system time zone.

**Memory.** Editing a lesson whose category is outside the usual three works again, memory search loads its embedding model in the gateway when the helper process cannot start instead of falling back to keyword search, recall keeps facts and episodes on a store with a long daily history, and the facts, episodes and lessons consolidation writes are found by memory search soon after they are written instead of waiting behind older rows. The memories and lessons a session starts with are picked from what you wrote rather than from a notice placed in front of it, on a Windows PC without AVX2 memory search falls back to keyword search instead of crashing the gateway, and with a memory provider replacing Crew's memory `kirocrew learn` says a slow gateway is busy instead of not running.

**Remote Crew.** A crew turned off no longer stays in the Crew switcher as a tunnel error, only a crew that really answered signed out is badged Needs sign-in, a relay host shows as connected in teammates' lists as soon as it is ready, and a relay Crew tab draws its own top bar. A chained Remote Crew that would loop back through the hub is dropped with the reason shown, a crew whose auto-connect keeps failing backs off up to 30 minutes and names a refused SSH key, and a remote session on a Coder workspace, boxd machine or sprite whose home folder name holds a space now starts. While the dashboard is offline the controls on Settings > Remote Crew, Launch included, are dimmed with the reason instead of sending requests nobody can answer, and the setup row says the AWS Session Manager plugin needs admin rights and links its install page.

**Cloud crews.** A rerun of an interrupted cloud launch finishes the stack it started instead of creating a second one that bills, a launch a gateway restart interrupted resumes and waits for its stack instead of being marked failed, and a launch that cannot confirm its release tag stops before creating anything. A launch from the CLI says its long install phase usually takes 5 to 6 minutes and which step it is on, and the delete confirmation for a cloud crew says its disk, chats, memory, files and settings go for good. A Kiro Managed Environment installs Kiro Crew on its own Python 3.12 or newer from your Crew's release channel and keeps both across later updates, `instances.managed_env_scopes` sets the sign-in scopes its launch asks for, and a failed launch step names the cause the machine printed.

**Desktop app.** An embedded video such as YouTube plays instead of failing with Error 153, the splash says what it is waiting for, an update left half applied shows the boot splash while it finishes instead of nothing, and the dashboard shows a loading sign while the gateway boots. The app reconnects to a healthy gateway that answers late instead of quitting, restarts the gateway on the new version after an update applied at the next start, and asks before an editor link opens a file on another machine's network share. On Windows and Linux it no longer reopens in full screen, its Press F11 hint stays above a relay Crew tab, and it no longer offers Update available for the version it is already running.

**Windows.** The System page reads the process list without starting PowerShell, a sub-agent start waits when the host is near its commit limit, which `kirocrew doctor` now prints, the gateway no longer stalls and exits when a slow thread start blocks it there, and a live session's MCP server is no longer stopped when the system briefly cannot open the session's process. An armed update survives a file-sharing lock, the desktop app stops its own gateway before an update replaces it and fully stops a hung gateway it started, and a task run that was progressing before sleep is not cancelled right after wake. Stopping Kiro's Chromium keeps its recent cookies, the agent's browser starts again after an unclean exit and on cloud VMs and containers whose host name changes on restart, and the computer use tools describe a Windows app by its name, such as notepad.exe.

**Windows files and tools.** Saving an artifact, importing a skill or creating a worktree again waits out or cleans up after a scanner briefly holding the file, saving a file in the files panel keeps its line endings, and an editor or a bundle export can read a log file while the gateway writes to it. Git for Windows and the built-in OpenSSH are found and trusted, text attachments, settings archives and hooks saved as UTF-16 or with a byte-order mark are read, a saved prompt saved as UTF-8 with a byte-order mark keeps its slash command, and an MCP server whose command is missing ends with one clear line. A path holding a typographic quote no longer breaks the system voice or the pasted sign-in, extras and update commands, and steering documents and AsciiDoc includes under an extended-length path are loaded.

**Install and update.** An in-app update or a re-run of the shell installer keeps the channel extras you installed, such as Feishu, WhatsApp, Teams and voice, and names any other package it left behind, Kiro Crew installs on Python 3.14 on Linux x86_64, and the shell installer tells Git Bash, MSYS2 and Cygwin users to use the Windows desktop installer or WSL before it downloads anything. `kirocrew update` installs the pinned KAS engine even when `agent.kas_bundle` is off and says to run `kirocrew restart` when the running gateway is still older than the installed one, `kirocrew doctor` shows the tested kiro-cli version range and warns outside it, and on Linux a service installed from the shell installer runs the version an in-app update installs. The update popup shows Update failed instead of staying on Updating and restarting when its restart request is lost, Settings > About offers Restart once an update is installed or armed for the next start, Check for updates works on a git checkout with a private HTTPS remote, a service installed from a Toolbox install keeps starting after Toolbox removes the old version folder, and stopping Kiro Crew also stops the processes it started when its launcher ignores SIGTERM.

**Languages and accessibility.** Each switch in Settings is one keyboard stop that reads out its name, state and description, wide tables with nothing focusable can be scrolled from the keyboard, the notification delete and channel Reply buttons show on keyboard focus, and screen readers announce each finished reply once, with a heading per message for stepping through the chat. The hand-written feature tips now show in the dashboard language, shortcut labels and the letter shortcuts themselves follow your keyboard layout, Japanese, Simplified Chinese and Hindi text lose their stray spaces, line breaks and doubled words, and German pages address you as du throughout. Chinese and Japanese replies stream as they arrive instead of in large chunks, and Bot and skill triggers match Chinese, Japanese and Thai text written without spaces.

**Security.** Command and shell checks are tighter and read more command layouts correctly, a command refused alone is also refused after another command on the same line, and several ordinary commands, such as a python heredoc, a PowerShell Select-String search, a `gh pr create` body that mentions ssh or a lowercase `-f` flag, are no longer refused. Credential redaction catches more secrets, including ones hidden by invisible characters, written with full width punctuation, inside a very long streamed run or in a long Cookie header, and a sign-in token pasted into the desktop app is no longer logged. Kiro's own Chromium download and a Linux desktop app update are refused when they do not match what Kiro Crew published, and an installed app updates only from the source it was installed from.

**Security for agents.** App sandboxes, installed app records, a project's own MCP files, Kiro CLI's own MCP registry and the git control files of the gateway's own checkout are better protected from the agent, a spawned session never gets a looser approval mode than the one that spawned it, a Bot under held limits can no longer change the record that holds its calls, a call an agent's own preToolUse hook refuses stays refused in task runs, sub-agents and workflow steps, a workflow step that names no agent is held to the profile's allowed agents like a named one, and text in memory or a pasted page can no longer pose as a live steering message from you. More dashboard routes, approvals, lessons, schedules, the Slack channel list and the Kiro sign-in status are limited to the owner and admitted Shared Crew teammates, an agent can no longer act on chats other than its own through them, MCP sign-in is hardened, and Windows path handling closes several gaps. An app agent's tools that the app marks as needing approval now ask before they run, an app's loops stop when its installed record cannot be read, tools in `hooks.auto_deny_tools` stay denied while the config cannot be read, MCP servers of a chat under a stricter sandbox run inside that chat's sandbox, a Claude Code chat asks before starting a project MCP server from a folder above its own, the agent's browser refuses a site whose name leads to this computer or a link-local address while intranet, VPN and proxy names still open, editing a custom MCP server no longer shows its environment values in clear text, and usage metrics name an app from a registry a company build ships only to the destinations that list that registry, sending `private` to the rest.

## [0.13.1] - 2026-11-21

A hot patch for 0.13.0: Bots that 0.13.0 held on every call work unattended again, and split view panes, queued messages and Fresh start behave after a missed turn or a restart. Conductor mode asks before it locks a chat that already has messages, apps that frame their own pages load inside a Remote Crew pane, and update, MCP sign-in, cloud launch, app store, Knowledge Library, Claude and security fixes land with them.

### Notable fixes

**Bots.** A Bot whose permissions name a bundle beside their rules no longer sends every call to the approval card, and the ask rules that hold wrote into the Bot's file are removed when the file still carries the whole set. Fresh start in a Bot chat now works past a message held after a restart, and the sidebar's Sessions list draws no empty Bot row while none of that Bot's sessions is shown in it.

**Chat, split view and queued messages.** A file opened from a split pane's reply or its diff Open button opens in the side panel and switches the panel to that pane's chat, except while the gateway is offline, when the chat stays in view. A split pane or Crew Members thread re-reads itself when the turn it missed ends, and a message queued behind a turn cancelled before it started runs instead of waiting. A queued message restored after a restart says on its card that it won't send on its own, and in a crewmate chat that card offers Send now, Edit and Cancel.

**Conductor mode.** Turning on the conductor mode switch, right of the permission button, in a chat that already has messages asks you to confirm first, because it cannot be turned off for that chat, and the dialog has a Don't show this notice again box. Switching such a chat to another agent says why it was refused instead of showing the raw error.

**Updates.** Choosing Remind me tomorrow or Skip this version in the update prompt stops an unattended build of that version at once, so it no longer uses memory and then installs the version you put off.

**MCP servers.** The MCP Servers tab offers a sign-in for an OAuth server whose 401 carries no challenge, when the server publishes protected resource metadata that names that endpoint. A server the MCP gateway stopped at its 30 second start deadline gets 60 and then 120 seconds on its next tries, so a slow server can finish starting.

**Cloud crews.** A cloud crew launch on an automatically picked subnet retries in another Availability Zone when EC2 has no capacity for the size, stops retrying when you cancel, and names the zones it tried in its final error. A packaged install on a machine without git confirms the release tag over HTTPS, so its cloud crew runs your release instead of the development build from main.

**KAS, AWS profiles, apps and browser.** A stored Kiro CLI pick whose KAS check got no answer at startup is asked again after 1, 5 and 15 minutes instead of waiting for a restart, and the project AWS profile picker answers before the dashboard gives up, reporting a profile that waits on a login as unavailable. The App Store listing answers within 5 seconds while app.json fetches run, and the browser tool reinstalls its engine by itself when an update removes its interpreter, showing the install under Settings > Browser.

**Chat display and reconnects.** A chat row with nothing to show, such as a quiet turn that only changed files or a reply that is only a steering note, no longer draws an empty bubble, and the turn footer stays on the last reply you can see. When a proxy in front of the gateway ends the dashboard's connection with a normal close, the dashboard reconnects at once without flashing offline.

**Apps.** An app that frames its own pages, such as a document editor, loads inside a Remote Crew pane instead of showing "misdirected request". An app that forwards the dashboard to a remote browser can start again, because the local sign-in token is issued to app backends as it was before 0.13.0's change to it.

**Crew mode, agents and hooks.** A conductor chat opened outside any crew shows as a plain chat, the agent picker stays outside a crew, and a worker's mark is named. Add abilities carries an agent's rules beside its policy bundle and says why a block is refused. A custom agent on KAS sees the spawn tools up front, a spawn the Kiro CLI engine cannot serve names the real cause, and the spawn lists mark agents that have no tools. A hook's `tool_input` is built from the call's own parameters.

**MCP, cron and Slack.** An edition's MCP server keeps its launch arguments when the Crew store names it. A cron job prints the MCP not ready warning only when it changes, and that warning no longer makes two cron results look different. A reply typed in a Slack thread linked to a session tells the agent which thread it is in.

**KAS and Knowledge Library.** The grant vault accepts the kiro-path-client sign-in key and keeps an organization's MCP sign-in. Knowledge Library extraction runs through the background runtime on KAS, stops at once when Kiro CLI is signed out, and stops a batch's queued items at the first refusal.

**Claude.** Crew no longer pins the model in `settings.local.json`, and when a model picked earlier is refused after a restart, the message names the model on offer.

**Telemetry.** Every model turn that lands is reported once, whichever engine ran it, so Slack, Telegram, cron, heartbeat, task and subagent turns are counted too.

**Security.** The shell safety checks no longer refuse a URL query that joins ids with "+" as a credential, or a read only search line such as grep piped to head as a file upload. A file upload refusal names the forms that pass, and a refusal that names an AWS credential variable carries guidance.

## [0.13.0] - 2026-11-16

Conductor mode, previously called Ultra Mode, is now generally available: it is on in every standard build with nothing to turn on, a new chat's composer offers its switch, and its crews plan from the goal, correct their own workers mid-round and pause and resume as one. A session that needs you can now be answered from the sidebar or from your own Slack, Discord, Telegram, Webex or Feishu DM, chat gains reopen, fork, prompt optimizing, a preferred reply language and a Continue that waits out a usage limit, and the Files and Git panels lead with what the agent changed. Connections and their OAuth apps share one Settings page while MCP Servers gets its own Customize tab, Settings gains an Advanced page for every config key and an About page that holds the release notes and shows the next update before it arrives, Bots pick their own harness without a preview, on Linux a settings file edited outside Kiro Crew waits for your review, and Kiro Cloud Sessions, Kiro Crew's own sign-in for connections and worker chats on another harness arrive as previews.

### Conductor mode, generally available

- **On for everyone**: conductor mode has left Settings > Developer > Feature Previews and needs nothing turned on, a new chat's composer offers the conductor mode switch and an ongoing chat offers it right of the permission button, its chats run on the `kirocrew-conductor` agent unless `agent.crew_mode_agent` names another, and Settings > Chat > Sessions > Start New Chats in conductor mode (off by default) starts every new chat in it.
- **A conductor that checks its own work**: the conductor plans from the goal first, tests its plan before it starts, takes sensible defaults instead of asking, checks each worker's new work for drift on every patrol and re-plans only the item that went wrong, looks at every open item each hour, and sends to and closes its own workers without an approval prompt.
- **A Board you can steer**: Pause all on the Board stops every running worker, sub-teams included, until Resume all, even across a gateway restart, the Workers tree folds under each lead and names the machine each worker runs on, the Board shows each item's whole text, and the chat says when a run is done or stopped.

### Answer what needs you from anywhere

- **Reply from the sidebar**: resting the pointer on a session that waits on you, or pressing the right arrow key on it, opens a card with its recap, every approval and question in full and a quick reply box, and Settings > Chat > Sessions > Quick Reply Card on Hover turns it off.
- **Notes in your own chat apps**: under Settings > Notifications > Sources each source row gains Deliver to, which also sends its notes to your own Slack, Discord, Telegram, Webex or Feishu DM while that channel is connected, critical notes only unless you lower the floor.
- **Quiet when you need it**: Settings > Notifications > Sound > Mute sounds silences sounds for an hour, two hours or until a time you pick, the App sessions list under Sources mutes the chats an app opens, and every source row's tip says when it fires.

### Updates you can see coming

- **The next update, before it lands**: when a newer version is announced, Settings > About shows an Upcoming update block under Update with its version, expected date, up to three highlights and a link to the full release notes, and it takes effect the next time you restart Kiro Crew.
- **Restart when you choose**: in the desktop app, Settings > About adds Restart gateway, which restarts the gateway the app runs on this computer without updating and reconnects once it is back.
- **An About page that tells the truth**: Settings > About now also holds the release notes that had their own Releases page, shows the answer of the newest update check, names the newer image a container install can pull, and keeps a skipped update skipped for that version across snoozes.

### Chat that works your way

- **Reopen and fork**: Cmd+Shift+T (Ctrl+Shift+T, or Alt+Shift+T in a browser tab) reopens the session you closed last, `/fork <prompt>` continues in a copy of the conversation, a reply's More menu adds Fork with another model, which opens the copy's model picker, forks keep their parent's sidebar color, and an incognito or temporary chat's header menu offers Keep this chat, which copies it into a regular session.
- **Shape what you send**: Settings > Chat > Composer adds Optimize Before Sending, which rewrites your message on Send and leaves it for you to check, Settings > Chat > Transcript adds Preferred Reply Language (code, commits and pull request text keep the project's language), and a saved prompt in `~/.kiro/prompts` whose front matter sets `slash_command: true` answers to `/<file name>`.
- **Keys you choose**: Settings > Chat > Composer adds "Require a second Escape to stop the turn" and "Recall Sent Messages with Arrow Keys", Cmd+Shift+U (Ctrl+Shift+U) opens Upload file, Option+Shift+R (Alt+Shift+R) refuses the waiting tool call, and pinning a session tab makes a sidebar click open a new tab beside it.

### Follow-ups, links and limits

- **Send follow-ups with one click**: Settings > Chat > Composer > Send follow-ups with one click (off by default) turns a follow-up card's Start into Run, which sends the card's prompt to the new session at once, in a new chat or on a separate copy of the project, instead of leaving it in a message box.
- **Link addresses**: resting the pointer on a link in chat for a moment shows its address.
- **Wait out a usage limit**: a usage limit error card says in your own time when the limit resets and offers Continue automatically after that time, which picks the chat up once the limit opens again, and `telemetry.plan_alert_pcts` sends a note when your plan's credits used cross the percentages you list.

### Messages and the composer

- **Edit and quote in place**: a message you sent shows Edit & Resend beside Copy on its own row, clicking the text of the quote card staged in the composer jumps to the quoted message, and a pin of your own message in the side panel's Pins tab has Put in composer, which puts its text back in the message box without sending it.
- **Specs by name**: typing `@.kiro/specs/` in the composer lists your spec folders first, so a spec can be attached by name.
- **Tables and reasoning, opened your way**: a table's Widen choice now applies to every table in chat and is kept across reloads, and Settings > Chat > Transcript > Reasoning starts expanded opens reasoning rows with their text showing.

### See what the agent is doing

- **What reaches the chat**: the side panel's Context breakdown tab lists every global, project and folder steering file with when it applies and whether it reaches this chat, and the message box's context popover shows the prompt cache hit rate, while a reply whose turn rebuilt the prompt cache says Cache rebuilt in its footer, with the reason in an info tip.
- **A quiet turn says so**: a running turn with no new output for about 45 seconds shows a "Quiet for" timer in the chat footer, a pill above the composer counts the MCP servers still connecting, and composer uploads show their progress and a Stalled note.
- **After a restart**: the notice that a restart turned Trust or Reads off has a Turn Trust back on (or Turn Reads back on) button, queued prompts that will not survive a restart are marked, and the interrupted sessions banner above the Sessions list can be closed and leaves out turns cut short more than a week ago.

### Files, viewers and the Git panel

- **What this chat changed comes first**: the side panel's Files tab opens on Edited, the files this chat created or changed, newest first, each with Show changes, while Browse walks the project folder and a row's menu adds New file….
- **Edit and read in place**: JSON, CSV and HTML files gain an Edit toggle in their viewer, Alt or Option with the scroll wheel zooms an image, the side panel file menu adds Pop out to window and Print or save as PDF…, a `plantuml` code fence draws as a diagram when the gateway host has PlantUML, and an artifact's versions gain Compare with, which shows two versions side by side.
- **Git and your editor**: the Git panel adds Branch changes, everything the branch changed since its base, Settings > Display > Remote editor adds Open in VS Code over Remote-SSH for files on a remote gateway, and in the desktop app Cmd+click (Ctrl+click) on a chat diff opens the file in VS Code at that line.

### A sidebar that tidies up

- **Folders in one step**: a folder's menu adds Close sessions and delete…, the Sessions list menu adds Collapse all folders, and Folder settings take a Default first prompt that each new chat started from that folder begins with.
- **Chips, tags and search**: the Sessions list menu's Refresh PR status re-reads every chip now and the Filter menu's Remove merged PR chips clears every merged one, clicking a status chip pauses or resumes just that filter while only its X clears it, the Assign tags picker's search box finds, creates and picks a tag from the keyboard, Settings > Chat > Sessions > Project tags turns off the tag each chat gets from its project folder, and sidebar search lists matches best first with why each one matched, keeps a quoted phrase whole and leaves out a word written with a leading `-`.
- **Counts, colors and tabs**: Settings > Chat > Sessions > Include Subfolder Contents in Folder Counts makes a collapsed folder show all it holds, the Filter menu's Folder order adds Move folders with unread chats to the top and `dashboard.unfiled_sessions_above_folders` draws sessions in no folder above the folders, the custom colors you used come back as a row in every color menu, and the session, terminal and embedded chat tab strips gain a List all tabs menu.

### Bots

- **Choose a Bot's harness**: the Agent harness row on a Bot's profile leaves preview and lists only the harnesses Bots can run on here, Inherited follows Settings > Agent Harness, and when a Bot has to stay on KAS a bell note names the exact entries in its file that keep it there.
- **A catch-up that checks first**: the card a Bot posts when you come back now checks the files, deploys and tickets it names in a read-only turn, says what it is checking while it is prepared, shows each pull request's checks, review and merge state, and is skipped when nothing changed.
- **Dashboards, sessions and limits**: a Bot's Dashboard tab gains Download as HTML, which saves the page as one file that opens offline, the chats a Bot opens now stay on its Sessions tab and off your Sessions list unless you turn on Show in my Sessions list, Workers at once caps how many workers it runs, and its Goals tab shows the credits its work used.

### Harnesses and agents

- **Steer across harnesses**: one session can now steer a running Claude Code, Codex, Goose, pi or OpenCode turn in another session instead of queueing behind it, turns Claude Code starts on its own show up with their permission cards, and Codex native sub-agents get their own Subagents cards.
- **Know which harness runs**: MiMo Code joins the harnesses under Settings > Agent Harness, run through its own ACP server inside the sandbox, the composer's model chip shows the harness's logo, named "Runs on" in its tip, when a session runs on a harness other than the install's, and Settings > Agent Harness folds each harness's details behind a summary so the picker comes first, and on Claude Code the / menu lists the chat's own commands and skills and the model picker adds an Ultracode switch when the model offers it.
- **Tools and agent files**: Settings > Developer > Agent MCP servers adds the dashboard and debug tool sets to the default agent in one click, a chat asks which file to use when two installed packages ship differing agents with one name (`kirocrew agent pin` changes it later), and on KAS a Deny can carry a reason the agent reads.

### Safety you can review

- **Edits made outside Kiro Crew wait**: on a Linux host with the sandbox, a change to `config.json`, `config.local.json`, `denied_commands.json` or `computer_use.json` that Kiro Crew did not write no longer applies by itself, and a bell note and a dot in Settings lead to a card in Settings > Security that lists each changed key to Apply or Discard, which a gateway without the dashboard can do with `kirocrew config pending apply` or `discard`.
- **Deny patterns and guessed writes**: custom deny patterns in Settings > Security can be edited and sorted A to Z, `agent.deny_override` set to false makes every deny-rule refusal final with no override card, and the batch write guard (`hooks.batch_write_guard`) is now on by default and refuses a write sent beside a read only when it quotes an id or value the agent has not seen yet.
- **Hooks, rescanned and per folder**: Customize > Hooks adds Rescan hooks folder, so a new hook script applies to new chats right away and one that was rejected is explained on the Logs page, and on KAS the hooks a project folder's own agent declares run once you press Turn on in the notice a new chat there shows.

### Sandbox and governance

- **Read-only folders**: `agent.sandbox_readonly_paths` lists folders the sandboxed agent may read but never write, and `agent.sandbox_readonly_exceptions` keeps chosen folders inside them writable, enforced by the OS sandbox on Linux and macOS.
- **Choose the registries Discover asks**: a governance policy's `external_access.registry_hosts` names the skill and MCP discovery registries the Discover pages may query, and the stricter of it and the edition's own policy wins.
- **Decision models your administrator allows**: a governance policy's `capabilities.decisions.scopes.providers` list allows or refuses each decision model by its id (`jev`, `plumb-4b`, `strands-decider-2b`, `laya` or `sagemaker`; an address you typed yourself is not on the list), and the Decisions (Jev) card under Settings > Developer > Feature Previews greys out a refused model as Not allowed by your administrator, or shows only your administrator's notice when the policy turns decision models off.

### Kiro Powers

- **See what Kiro installed**: Customize > Kiro Powers lists the Powers and Agent Plugins installed for Kiro in `~/.kiro/powers` and says why each one is not loaded, since none of them reach your sessions yet.

### Schedules and workflows

- **Act on many jobs at once**: check jobs on the Schedule page to Pause, Resume, Run now or switch Run at exact time for all of them, a job that runs at its exact time carries an Exact time badge, and a script job's Logs tab adds Hide idle runs for the runs that ended in a skip.
- **From the form and the CLI**: the job form's Once runs a job one time at a date and time you pick, `kirocrew cron update` now changes a job's `--model`, `--timezone`, session flags and Schedule page `--folder` in place, and the sub-agents a silent job starts no longer fill the bell with their completions.
- **Retire a workflow**: Customize > Workflows adds Remove from library, which stops its `/workflow` command while its past runs keep working, and an agent step in a workflow script can pick the harness it runs on.

### Watches

- **Review comments wake more watches**: a GitLab merge request or Bitbucket pull request watch now wakes its session when review comments change, as a GitHub watch already did, and a pull request watch the agent starts with `wake_on_terminal` wakes once when the pull request merges or closes.

### Channels

- **Feishu both ways**: Feishu reads the images, files, voice notes and videos you send, answers with local images as picture messages, and lets the agent message you first, so cron results and sub-agent completions reach you there.
- **Voice notes, topics and files**: with `whatsapp.auto_reply_to_voice` on and Polly as the voice reply provider, a WhatsApp voice note is answered with a voice note, Telegram takes a topic in a private chat as a send target, and a long text file sent on a channel reaches the agent whole instead of cut at the inline limit.
- **Slack code channels**: with `slack.code_channels` on, a code channel on a git repository runs in its own worktree with a diff view and a context bar, its dashboard session carries a Slack code channel badge, and agents can read the owner's replies in a tracked Slack channel.

### Slack

- **Reconnect in place**: the Slack panel in Settings gains Reconnect, which applies tokens and an owner ID you just saved without a gateway restart and never switches the connected workspace.
- **Agent and approval mode**: a code channel's kickoff message carries an agent picker and, for the channel's owner, an Approval mode menu, `/kirocrew agent <name>` and `/kirocrew trust ask|reads|all` change them later, and the Code channels card sets whether a new code channel's session starts on Normal, Reads or Trust.
- **Helpers and restarts**: Settings > Channels > Slack > Code channels > Let code channels start helper agents (off by default) lets a code channel's own session start and follow worker sessions in its folder, and after a gateway restart a code channel picks up its interrupted work by itself, with a Resume button only you can press if it is cut off again.

### Memory and knowledge

- **Embeddings through Ollama**: setting `memory.embedding_provider` to `ollama_http` sends memory and knowledge text to the Ollama server at `memory.ollama_url` with `memory.ollama_model`, on this machine by default or a remote https one with `memory.ollama_allow_remote`.
- **Find and fix what you stored**: Customize > Knowledge reads saved Outlook `.msg` emails, PowerPoint decks and Excel workbooks, sorts by date added and filters by a date range, a folder source's ignore patterns can be edited after you add it, and the Memory tab's Lessons card gains a search box and an Edit on each lesson that keeps its scope, tier and NOT-clause, beside a Repeated failures card that lists tool calls that keep failing and drafts a lesson from one.
- **Recall tuning and a cleanup list**: `memory.session_affinity` and `memory.recency_boost` (both 0, so off, by default) favor memories from the current session or from recent ones, and with `memory.dream` set to `propose` an offline pass lists the copies, near-copies and stale rules it would clean up for `kirocrew memory dream list`, while applying nothing, and `memory.extraction_instructions` tells consolidation in your own words what to keep and what never to store.

### Voice, desktop and themes

- **Voice**: the Read aloud bar gains Pause, Resume and Read again, on a phone, sliding up and to the right on the hold to talk bar sends or steers (Settings > Voice > Slide up and right to send), Tell the agent this was dictated adds a note to dictated messages, the recording strip and dictation panel show how long you have been recording, locking the screen stops a desktop dictation and keeps it as an unsent draft, and Codex (OpenAI, experimental) dictates with your Codex ChatGPT sign-in once the `voice-codex` extra and the Codex adapter are installed.
- **Desktop and display**: Settings > Display > View adds Show tray icon under Desktop app and Show search in the top bar, which hides the search box so the CPU, MEM and DSK readings keep their place, and the shortcuts reference says when your summon hotkey fell back or could not be registered.
- **Themes and terminal**: a theme pack can replace the desktop boot splash art and choose the code views' syntax colors, the local theme install field gains Browse…, the Custom font picker lists the bundled web fonts such as OpenDyslexic, Settings > Display > Terminal adds Copy on select, and the terminal gets bindable keys to close and switch tabs and to toggle the side panel terminal.

### Remote Crews and deep links

- **Deep links**: `kirocrew://chat?crew=<id>&sid=<session>` opens a remote crew's session in the desktop app, `kirocrew://remote-crew/add?host=<ssh host>` fills in the Settings > Remote Crew add form without saving anything, and `kirocrew://apps/detail/<name>` opens an app's details.
- **Remote Control**: `kirocrew remote-control on` (off by default, and it needs the relay lease settings under `tunnel`) lets your Kiro account reach this Crew from your other devices, a personal Crew holds its relay lease with its owner's own Kiro sign-in, Settings > Remote Crew then shows a card that turns it off in one click, and with `tunnel.relay_viewer_enabled` the desktop app's Crew switcher gains a Team Crews group whose rows each open a remote Crew in its own window.

### Apps

- **Built-in apps**: Meetings exports one output as Markdown or HTML or every output as one HTML bundle, Ops Mission Control shows your incident.io on-call shifts, Crew Companion reminders take a schedule you set by hand, Issue Radar crews and Auto Improvement work GitLab repositories (Issue Radar can also wake a crew the moment a labelled issue appears, or on an @mention with Answer @mentions on), and Dev Fleet creates a worktree at the newest stable release.
- **Install and trust**: `kirocrew app install` takes a GitHub or GitLab git URL as well as a folder and clones it with your own git sign-in, an app's store page shows the links its `app.json` declares as buttons, and the trust dialog says when an app approves tool calls in its own background sessions or lets your chats reach the sessions it runs.
- **For app builders**: the App Kit serves TypeScript declarations for `@kirocrew/app-sdk`, ready-made issue list components and a Python backend SDK, and an app can keep agents from writing its own folders with `agentReadOnlyDirs`, declare agent tools it serves itself, run its own cron job now, read and clear its own bell notes, open desktop windows from its manifest, show the pull request panel, and read or search one Linear team's issues once a Linear API key is saved as `LINEAR_API_KEY` in Settings > Secrets.

### Connections

- **One page for connections**: Settings > Connections now holds every provider card and opens a card's OAuth app in place, the six Google products share one Google entry and one OAuth app, and MCP servers and their sharing move to their own MCP Servers tab under Customize, beside Skills.
- **Stop asking for one tool**: each tool in a server's tool list under Customize > MCP Servers gains an Always allow toggle, and an approval card's Trust menu adds Always allow this tool, so that one MCP tool stops asking until you turn it off the same way.

### For scripts and remotes

- **Models, policy checks and temp leftovers**: `kirocrew models` lists the names `--model` accepts on this install and `kirocrew models <name>` checks one, `kirocrew agent validate` checks agent files offline, `kirocrew policy explain --json` prints one answer as a JSON object and `--batch FILE|-` answers a JSON Lines file of checks in a single start, and on Linux `kirocrew tmp reclaim <path>` removes an entry directly in `/tmp` or `/var/tmp` only when it is yours, unchanged for 30 minutes, holds no git repository and no running process of yours uses it, keeping anything in doubt with the reason (`--dry-run` removes nothing).
- **Room and branches for Bots**: Settings > Chat > Sessions > Sessions per creator sets how many sessions one Bot or agent can keep open at once, from 10 to 450 (50 by default), and `agent.member_branch_prefix` (default `crew/`) sets the front of the branch the gateway cuts for a Bot's new worktree, so personal-branch rules on your remote can match.
- **Traces for your observability stack**: `telemetry.traces_enabled` (off by default) records one trace per agent turn with its model, tokens and tool calls but never their text, each model call, compaction, approval wait and steer inside the turn, and each conductor mode round and workflow phase, and `telemetry.traces_otlp_endpoint`, with an auth header kept in Settings > Secrets, sends them to Langfuse, CloudWatch or any OTLP collector, while `kirocrew trace show` prints one turn as a waterfall from the local span files.

### System and tips

- **Where the memory goes**: the System page's Sessions tab counts everything Kiro Crew runs in its memory total and opens a Memory by part breakdown, and its sessions table shows each session's share of credits with sub-agent spend included.
- **Every tip in one place**: Settings > Chat > Discovery > All tips lists every feature tip, including the ones you dismissed, and tips now take you to what they describe.
- **Every setting on one page**: Settings > Advanced lists every config key, so a setting with no control of its own can be changed without editing `config.json`, and keys about the sandbox, approvals, sign-in and channels show there read only, while Settings > Security > Safety switches lets the owner turn `mcp.protect_kiro_permission_rules` and `mcp.honour_auto_approve` on and off.

### Usage data and privacy

- **Privacy, plainly**: usage data is now on by default, recorded on this machine within disk caps, and the public build sends a reviewed list of product metrics to Kiro telemetry only after the first-run Privacy chapter or a terminal notice has named it, while `telemetry.enabled: false`, `KIROCREW_TELEMETRY=0`, `DO_NOT_TRACK=1` or an earlier opt out keep it off.
- **A Privacy chapter that asks once**: the chapter says what is and is never collected and where it goes, offers Keep on and Turn off, is skipped when you already turned usage data off, and no longer comes back each day, while an install that is off only because an older build wrote `telemetry.enabled: false` into its config is asked once, with Turn on performance metrics or Keep off.

### Lighter and faster

Each dashboard tab now receives only the session rows that changed and only the stream of the chats it shows, the Older Sessions list is served from an in-memory index built in the background after start, and a new or reopened session's first prompt no longer waits for Kiro Crew's own tool servers to load or for your own MCP servers to connect, while every kiro-cli install now sends the same small request instead of every Kiro Crew tool in full. Tabs restored at start come back as sidebar rows and load their history when you open them, the dashboard's first load fetches 11 files instead of 346, and a start replays only what changed since the last one, so a large data home starts faster with far less memory, while on a Mac the local embedding model no longer keeps about 590 MB after its first long input. With `session.idle_compaction` on (it is off by default), an idle chat is compacted once just before its prompt cache expires, so your next turn sends a summary instead of the whole history.

### Previews you can turn on in Settings > Developer > Feature Previews (Preview)

- **Sign-ins and secrets**: Secrets vault redesign turns Settings > Secrets into a list with a detail pane whose entries can also be logins or notes and show where each is used, and a browser sign-in card can fill a login saved there or save the one you type, without the agent seeing either, and GitHub sign-in by Kiro Crew lets Kiro Crew hold the sign-in itself for GitHub, Asana, the six Google connections, TickTick, more cards on Settings > Connections and the MCP servers you add yourself, for chats on KAS, Claude Code, Codex, Copilot, pi, Strands, Goose and DeepSeek, Windows included.
- **Worker chats elsewhere**: Agent Harness for worker chats lets a main chat start each worker chat on another harness such as Claude or Codex, and ACP runtime sharing runs the new chats of each harness you switch on (Kiro Agent, OpenAI Codex, Claude Code, Goose or DeepSeek Harness) in one shared background program to save memory, while they still reply at the same time.
- **Fresh dashboards and bridged approvals**: Mark out-of-date Dashboard fields flags what a Bot has not rewritten for a day, Wake bots to update out-of-date fields asks it to, and Send pending approvals to chat apps tells the chat apps your notes reach when a tool waits for approval, with Approve and Deny buttons in Slack and an approve or deny reply in your Telegram, Discord or Webex DM, answered only by you, while a single-choice question card gets one button per option in Slack and is answered by replying an option's number on the other three.

### More previews you can turn on (Preview)

- **Kiro Cloud Sessions**: Settings > Session Environments (which still needs `KIROCREW_DEV_MODE`) adds Kiro Cloud Sessions profiles, so a KAS chat signed in with a Kiro account that has Kiro Cloud Sessions runs entirely in its own cloud sandbox once you pick the profile in the "Run this chat on" menu.
- **Shared Crew over AWS SSM**: with Shared Crew on, Let teammates join over AWS SSM (applied after a restart) adds an AWS SSM tab to Invite, whose one-time link lets teammates in your AWS account open this Crew, and a teammate's messages show in an outlined bubble.

### Notable fixes

**Chat and approvals.** A fork keeps its "Fork of" name until its first message names it, an untouched artifact companion chat or an app's unsent draft session no longer lingers, a Side Chat or reply thread on an incognito or temporary chat keeps memory off as its chat does, and a busy gateway no longer runs a turn without its system prompt and memory. A message you are sending survives switching away and back, edit and resend keeps running sub-agents and stays open when it is refused, a failed part of a reply shows in place with a working retry, a reply held up by a throttling model provider says so instead of reporting an unstable connection, and Resume after a busy memory pool sends the message that failed instead of the one before it. Running /compact now reads as compacting, on the sidebar row too, and queues sends during it, a reply's last word shows with the rest instead of after the turn wraps up, Ctrl+D on a Mac deletes forward in the composer instead of splitting the view, and embedded chat panels no longer switch each other back forever.

**Bots, crews and sub-agents.** A Bot's thread follows the Bot's model when you change it, replies you pick on a Bot's Dashboard are added to your message instead of replacing each other, Enroll as bot on a custom agent creates the Bot instead of failing, and a starred Bot's dot in the dock shows only for an unread reply and clears once you read it. A conductor mode row keeps its unread dot beside the crew's status line, and a finished Board row no longer reads Needs a decision. A file a nested sub-agent sends shows in the chat its spawn started from, a sub-agent waiting on its own sub-agents in a temporary or incognito chat resumes when they finish, and a nested spawn is judged by the spawning agent's own profile.

**KAS.** An unpinned KAS chat starts on the model kiro-cli's `chat.defaultModel` names, an `/effort` level kiro-cli refuses is reported, a chat keeps its agent role when the restart after a kiro-cli compaction fails, and the model picker fills when you signed in only through Kiro Crew. An MCP server you switched off stays off in the KAS sessions of agents, Bots and sub-agents, KAS MCP servers send a named user agent from the header bridge, a queued managed server is waited for while the connect queue moves, a backend stays failed when its initialize answer arrives late, and a remote server's sign-in waits five minutes for your consent. An agent's shell allow list keeps up to 1,024 commands and names any it cuts, the telemetry-off notice shows once per chat, a chat whose built-in tools did not start in time says so plainly, and a host that cannot run KAS exits 3 while `kirocrew kas login` leads with the cause of a network failure and `kirocrew doctor` names it when Kiro Crew is not signed in.

**Codex, Claude Code and other harnesses.** Codex chats get your global and project steering, run the agent's hooks that cannot refuse a tool call, such as the audit log hook, and leave nothing of an incognito or temporary chat on disk, and `kirocrew doctor` shows the Codex adapter and its version. Codex runs from the host's own codex when it meets the bundled version, its shell commands run inside Kiro Crew's own sandbox once its adapter offers an external sandbox (until then a new chat says they cannot run), and Strands CLI 0.2.4 is accepted instead of read as the wrong version. Claude Code's model picker lists the newer models your own Claude settings already allow, and Settings > Overview > Usage counts every session on every harness, each cron and channel run included, and shows tokens and dollar spend on Claude Code instead of zero credits.

**Sign-in and connections.** A Crew OAuth sign-in no longer fails at random or leaves GitHub showing a stuck Test, and a browser sign-in fails at once when its callback returns to a near-miss path. An IAM Identity Center sign-in finds a Kiro profile listed past the first page and names the start URL and region when that lookup fails, and a Kiro sign-in whose gateway connection drops says so instead of showing a raw fetch error, and the Kiro sign-in card says which account Kiro Agent runs as when Kiro CLI is signed in too. Connect no longer fails its own safety check on an MCP server with its own authorization server, says why when a provider refuses a sign-in, shows on the Atlassian card the redirect address an organization admin must allow, and on a host without kiro-cli says to install it.

**Channels.** Feishu keeps a picture visible in the dashboard after the turn and reads the files in a post, an expired Weixin session shows as disconnected and a redelivered Weixin message runs once, and a WhatsApp photo or file sent while the agent is busy is no longer handed over as a deleted file. A Slack session's title reads as plain text, Slack falls back to a message update when a response URL is refused, a message you typed in the dashboard is labelled as sent from Kiro Crew, and an agent switch on a Slack thread's tab applies to the thread's next message. Telegram counts reply length in UTF-16 units, keeps its cursor moving past a malformed update and names a network failure instead of the bot token, a muted Discord, Telegram, Teams or Webex chat denies an approval at once instead of waiting it out, images from a dashboard turn are mirrored to every channel without printing host paths, and a reply's option markers no longer show as raw text outside the dashboard.

**MCP and config.** An MCP server left out because its program was missing is mounted again once the program is back, without a restart, and turning a server on or off no longer rewrites Kiro Crew's own `mcp.json` when it cannot be read, which lost every other server in it. An `mcp.json` saved as UTF-16 is named under Customize > MCP Servers instead of its servers quietly going missing, and a chat with many local MCP servers that starts above the memory ceiling is no longer restarted at every check. `kirocrew config set --file --local` writes the local overlay instead of overwriting `config.json`.

**Desktop, updates and install.** The desktop app turns GPU use off on hosts without a GPU such as remote desktops and virtual machines, waits out a local gateway's cold start on every platform, and opens the new version on a cold launch on a managed Mac. An update you set to install shows as set on Settings > About, What's new and the update dialog alike, cannot be set before the update check has named its version, and is still installed when you quit the desktop app a second time while it stops the gateway, or leave Settings > About while one an agent asked for is downloading. The installer checks free space first and removes a failed first install, prints the exact PATH line for your shell, refuses a pip below Python 3.12 and retries the interpreter download on the system certificate store, and `kirocrew service install` on a Mac recovers from a service left loaded without its file.

**Windows.** Pods run where Task Scheduler is present, tools on `PATH` resolve with `PATHEXT`, an MCP server's `${SystemRoot}` or `${env:Path}` placeholder resolves in any letter case, copied pip lines work in cmd.exe, and background chat starts stop after one policy block. The gateway no longer exits at boot when a process scan fails, agents run this install's own `kirocrew` ahead of any other on `PATH`, and the desktop app recognizes its own gateway when your profile name has non-ASCII letters. Prompts, steering and links written as `file:///C:/` addresses are read, an admission policy or governance profile saved with a byte-order mark loads instead of denying everything, and private files such as app backend logs and Crew Companion reminders are readable by your Windows account only.

**Cloud launches and remote crews.** A `kirocrew cloud` launch names the VPC it picks when the account has no default one, refuses an `--ami` of the wrong architecture before it starts, and names the two recoveries when a chosen subnet has no working internet route, a blackholed one included. A failed or interrupted launch no longer reads as launched and says what it left in AWS, an EC2 quota or account check refusal leads with its cause, and a missing Session Manager plugin comes with the command that installs it. `kirocrew cloud doctor` now fails when a launch cannot go on and warns when it checks a Region your AWS profile does not use, and a Remote Crew connects even when a port your ssh_config forwards is already in use.

**Schedules, tasks and apps.** A task runner step fails on its own failure report and tells its chat, a task review chat reopened from History keeps saving to its own transcript, a workflow run ends when a ceiling trips inside a fan-out or its script raises, a rerun keeps its time limit and budget, a lifecycle script that cannot start is reported as failed, and a scheduled minute that a late timer tick skipped still runs. Update All names why a trust-gated app was not updated, turning an app on or off names any step that failed, a registry that cannot be fetched is named with how to fix it, and an open app page reloads after an install, update or Sync and starts fresh when you go straight to another app's page. An enabled app whose backend the gateway lost track of is started again, an app runs its enable step again after an update and takes the new version's agent defaults you never changed, an app's scheduled job registers even when another job has its name, and a local-source app update keeps its agent configs.

**Knowledge and memory.** A failed first ingest no longer blocks its retry, a folder source added again with a trailing slash is not added and ingested a second time, an ingest cut short at shutdown is marked failed instead of kept with nothing extracted, one malformed answer from the extraction model no longer fails a whole ingest, an archived Library item stays out of agent search, and a text ingest that fails extraction ends as failed. A memory fact refused for size goes to the next consolidation pass, one damaged lesson no longer blocks deleting the others, a search snippet stays on its match when folding lengthens the text, and saving the daily memory history no longer copies earlier days into today.

**Security.** Channel send and push destination checks are tighter, app tokens are issued only to apps the owner enabled, every approval decision is bound to a target its owner holds, and a Codex agent whose spec grants no tools is refused every tool call. A secrets file that cannot be read is refused instead of read as empty, built-in apps' credential masks reach the agent tool gate, an app's approvals and its owner's disable stay out of the app's own tree, and on Linux an owner-only switch stays sealed from a running sandbox after you save it. Ids that end in a newline are refused in Design Tweak, Meetings and the deck maker, SSH host keys stay readable for every masked agent harness, an allow-mode commands policy admits the shell commands it lists on KAS, and a metrics export no longer sends your `~/.netrc` login to the collector.

**Dashboard and languages.** Buttons that run a request keep keyboard focus on more pages, including Rescan hooks folder, Ops Mission Control, AWS Control, Spec Builder and the Strands provider picker. The dashboard says connecting rather than offline while it first connects, a restart the gateway refuses after accepting it clears Restarting… and shows why, a relay token renewal reconnects quietly, the top bar's credit panel shows an active bonus grant, a new browser no longer starts first run over when it cannot read the saved state, and the Sessions list keeps its folder headers painted while it scrolls on an iPhone. Dev Fleet, Issue Radar and Ops Mission Control read naturally in each language, a browser that asks for zh or zh-Hans gets Simplified Chinese, Hindi and Bengali words no longer split apart, and the Japanese and German first-run copy and several count lines are corrected.

**Also in 0.12.1 and 0.12.2.** Every fix those two patch releases carry is part of this release too and is not repeated here; see their sections for the update, KAS, Claude, schedule, security, Windows and accessibility fixes.

## [0.12.2] - 2026-11-11

A second hot patch for 0.12.0, on top of 0.12.1: Kiro Crew no longer restarts a running gateway to install an update, chats keep their approvals, queued messages and streams straight under failures, and the KAS engine reads more of a kiro-cli agent spec. Slack, Teams, Telegram and Discord keep each turn's reply in the right place, and security, Windows, cloud crew and accessibility fixes land with them. The Decisions model card gains a SageMaker endpoint option.

### Updates

Kiro Crew never restarts a running gateway to install an update. A new version downloads in the background, clicking Update only marks it for the next start, and the desktop app installs it when you quit. An install that was interrupted finishes at the next app start before the gateway starts, and the agent cannot write the record that arms an update.

### Notable fixes

**Chat and sessions.** An old approval answer no longer approves a later tool, approval cards stay answerable when a stop fails, and a streaming turn keeps running when its send fails late. A closed tab stays closed when its late save lands, a requeued message runs on its own row instead of a duplicate, a resume joins the agent already starting, and the reply that streamed before a compaction is kept. The agent greeting shows early, mermaid label images no longer load on render, and clicking a linked image opens only the viewer.

**KAS engine.** A kiro-cli agent's `allowedCommands` patterns (`\d`, `\s`, `\w`, `{n,m}` and Rust style expressions) and read `allowedPaths` are honoured at Crew's gate, shell allowlist grants survive a policy that pins built-in rules, and `trustedAgents` allows apply after every deny. An `mcp.json` `tools` allowlist and `useLegacyMcpJson` are read, a project agent file can switch a user-level MCP server off, a model pin the KAS model list does not offer is refused, a host with a too-old glibc is refused before the install begins, and a broken engine copy that kiro-cli left behind is moved aside once. Steering files that may be auto-included are sent by path instead of the whole tree, a runtime start no longer waits on an empty tree scan, spec hook context is sent again after a compaction, and Crew's MCP servers connect before the agent's own.

**Claude and other harnesses.** A start that dies at once reports the real exit status, a failed kiro sign-in is reported as unfinished with a one click retry, and a kiro-cli engine the host cannot run is reported as such. A Kiro CLI that rejects `--auth-method` is told once to update, its out of date card lifts when config leaves the KAS relay, and KAS users reach the Kiro sign-in from the account popup, where a bare refusal names the start URL before the region. A Claude session that asks for auto approval keeps Crew's tools beside a foreign settings file, `cli.json` is kept whole when the gateway cannot read it, and Codex Crew servers carry the gateway instance environment.

**MCP servers.** A user MCP server whose name contains a colon stays in the default agent spec, a Windows launcher is probed once whatever its spelling, a copied gateway entry drops its provenance records, and a dead pooled backend is named. The launch approval and settings cards of the MCP gateway behave, a KAS MCP sign-in is saved where KAS chats read it, a remote server's sign-in settings always reach the engine, and KAS says when it cannot sign in to a server with its own client. A KAS MCP server's launch reference is shared across sessions, and a conductor is told which of its worker's MCP servers failed.

**Bots, crews and the work ledger.** The Bot editor, agent picker and roster get four fixes, a Bot whose memory database was deleted reopens, and a `.kirobot` file that starts with a byte-order mark imports. A new chat never suggests a Bot's home folder, a Bot chat outside its own thread is told to do the work itself, and the custom agents tab lists spec files it used to hide while reserving their names. A folder agent named like a Bot is asked about instead of rewritten, the crew log writes its savepoints when a unit grew during the pass, and the work ledger says when an undo removed a write.

**Schedules.** Credential failures no longer count toward a job's automatic pause, stateless runs stay out of the session search window, and a run cut off by a restart is reported as such. A deeply nested `crons.json` value no longer blocks every save, and a scheduled approval mode of auto is refused when it comes from an app token. A `HEARTBEAT.md` saved with a byte-order mark is read like any other, and a paused job's cut run no longer promises a next run.

**Security.** Several file, link and permission checks are tightened on Windows and in the dashboard, including junctions, middle link folders, fixed tool lookups, file search scope, a file read check and a channel member check. The dashboard no longer trusts `localhost:3000` just because a data home is set, `boot.allow_terminal` refuses the dashboard terminal, and credentials are masked in long capability messages. Outlook's own links pass the link guard, an `oauth_endpoints.json` entry can clear a client id that was held back, and a shell call's recovered command is judged under the policy commands.

**Channels.** Slack keeps a review draft when posting or approving it fails, and an approval click stays on the chat that asked. Teams and Telegram keep a later turn's reply when an earlier turn ends, Discord starts a fresh session when its resume host stays unreachable and opens no new connection after closing, and a quoted directive line is dropped from channel replies. Slack formatted messages are legible in the bell, a linked Slack thread's turns run with the Slack runtime, and a channel's challenge prompt is no longer echoed into its thread.

**Cloud, pods and remote crews.** A cloud launch into an account without a host policy is refused, a denied launch names the action and points to the IAM policy, and end of input at a yes/no prompt counts as no. The cursor menu picks items past nine by number, only resumable found stacks are offered and never preselected, and list, status and destroy agree about a removed crew. A silent SSM crew or an origin refusal is explained instead of reported as a bad credential, remote crews forward every pane port, the SSH tunnel is marked unsupported on a Windows gateway, and a pod reports a systemctl or journalctl timeout and refuses a name with a trailing newline.

**Gateway, update checks and desktop app.** An update check lets its fetch finish and cleans up after a cancel, refuses an offer from a channel you left, and words each refusal clearly. A stable release now reaches the insider index and image, one failing cleanup step no longer skips the rest when the gateway stops, a refused systemd stop is reported instead of success, and dashboard sign-in writes and status reads no longer block the gateway. The desktop app bounds and rotates its gateway launch log, keeps its supervision steady, kills a hung renderer under Rosetta, and retries Windows installs through a brief file hold, and setup no longer asks for node on the bundled KAS route.

**Memory, knowledge and skills.** A knowledge folder keeps a file its scan could not see, the embedding rate limit lets one waiter through per token, and a Bedrock knowledge base counts each id once toward its cap. Office-held files open in the viewer and memory locks are kept. A transcript row with no role no longer stops context from reading on, and crystallize is told the candidate layout.

**Monitoring and workflows.** A GitHub pull request with over 100 passing checks counts as review ready, a rate limit stays retryable, and a GitLab merge request is reported as conflicting behind another blocker. Only the newest Azure DevOps status per check counts. A cancelled step fails in workflows and in task runner parallel groups, and saved task plans are refused while the task runner is off.

**Dashboard, keyboard and languages.** Delete, knowledge, Capabilities, Memory and issue radar buttons keep keyboard focus while they work, and the account Refresh button fits its label. The dictation preview keeps its line breaks, the `/connections` redirect keeps its query, and an SVG artifact keeps its stylesheet off the page around it. The crew board's failed attempts count is pluralized, desktop file links with a drive letter open, a link preview falls back when a title is blank, and creating a worktree names git's reason when it refuses.

**Decisions model.** The Decisions model card offers a SageMaker endpoint option with an endpoint name and region, and hosted options the organization's ceiling refuses are hidden. A refused configured endpoint reads as No model, and turning on consent for a refused host is refused.

## [0.12.1] - 2026-11-09

A hot patch for 0.12.0: the KAS engine and the Claude backend follow your
agent specs, hooks and MCP servers the way kiro-cli does, chats pick up after
a planned restart and queued messages wait their turn, and schedules run in
the right workspace with a bounded history. A broad set of security, Windows,
desktop and accessibility fixes lands with them.

### Notable fixes

**Chat and sessions.** Chats that a planned restart cut off resume, a queued
message waits while its card's editor is open and is checked again right
before it runs, and a session's own messages are never held behind its
sub-agents. A turn the backend refused for model capacity ends with a notice
instead of offering Resume, a streaming reply stays live on slow devices, and
unsent text in a split view or a Bot chat survives a page reload. If a
dashboard module fails to load, the page reloads instead of staying blank, and
a cleared chat no longer resumes in a folder you removed. A prompt whose reply
was too large to read ends its turn instead of leaving the session waiting.

**KAS engine.** KAS reads a kiro-cli agent spec the way kiro-cli does: tool
aliases, `allowedTools` globs, allowed shell commands and paths, and a grant
beside `deniedCommands` or `deniedPaths` keep their meaning, and spec hooks
get kiro-cli's field names, cover every call they name and run on scheduled
turns too. MCP servers take their settings from your kiro-cli `mcp.json` and
see the gateway's Kerberos ticket cache and ssh agent, and an unattended run
waits for a slow server to start. KAS answers `/context`, `/knowledge`,
`/code` and `/hooks`, the session start notice names a refused permissions
block or an unreadable `mcp.json`, and the engine install trusts your system's
certificate store and refuses a host whose glibc is too old before it begins.

**Claude and other harnesses.** On the Claude backend a session loads
workspace steering and the project's `AGENTS.md` and gets them back after a
compaction, a spec's `toolsSettings` allowlists are enforced, a Bot worker
starts with only the MCP servers it was granted, and an overloaded error is
retried. `/clear` is answered locally, Claude's own commands appear in the `/`
menu, auto memory stays off in incognito and temporary chats, and `kirocrew
doctor` warns about an outdated `claude-agent-acp`. A pi session now carries
the MCP servers its agent spec declares.

**MCP servers and connections.** The MCP tab lists servers an agent rebuild
dropped, a server added through Add Custom can be removed again, and `${HOME}`
and `${USER}` in a server's settings resolve on Windows. A refused connection
sign-in is reported at once instead of after 10 minutes, the Connections badge
sees sign-ins KAS holds, and a grant that just failed its check no longer
shows as connected. An unreadable global `mcp.json` is reported as unreadable
rather than corrupt, and sign-in callbacks that carry extra provider
parameters are accepted.

**Bots, crews and sub-agents.** A Bot shows as working while its worker
sessions run, closing a conductor closes the workers it manages, a conductor
wakes only when a worker's status changes, and a Bot worker keeps its own MCP
servers and the ones its `agent.env` resolves. Nested sub-agent runs show in
the root chat's sub-agents panel and inherit its trust, and a running
sub-agent stops auto-approving once that trust is revoked. Read aloud and
auto-speak work in crewmate chats, the task runner keeps an active run
resumable across a graceful restart, and the work ledger patrol stays armed
after every item closes.

**Schedules.** A scheduled run's tab opens in its agent's workspace, so its
sessions are no longer refused, a job keeps its wall-clock time across a
daylight saving change, and previews leave out the dates a job skips. Each job
keeps only its 20 newest run transcripts, scheduled commands get the same
`PATH` as agent sessions, and a run whose agent was renamed or uninstalled is
marked failed. `kirocrew snapshot --keep` run from a schedule now prunes older
snapshots.

**Security.** This release tightens several access checks, covering dashboard
sign-in, session ownership, channel senders, destructive and self-management
commands, sandbox file guards and Windows file access. Started off a terminal,
for example by a service manager, the gateway no longer writes its dashboard
sign-in link to the log (run `kirocrew token` for one), the desktop app's live
log no longer records the dashboard token, and proxied app requests no longer
carry it. KAS keeps PowerShell process control out of auto-approve, a
`deniedPaths` entry ending in `*` also covers the folders below it, and a
Claude session's switched-off tool on an MCP server whose name contains a dot
is denied. An unreadable sign-out or token refresh record now fails closed
instead of being saved over.

**Approvals and the sandbox.** Each approval mode says what it runs without
asking, Reads mode no longer asks to approve kiro-cli's own file reads, a tool
a hook blocked shows as blocked rather than done, and a malformed message rule
in `config.json` no longer breaks every chat turn. `max_memory_mb` no longer
stops Node and GraalVM tools from starting in scheduled runs (the new opt-in
`max_address_space_mb` sets that limit), and the sandbox cleans up after a
dead launcher so the runtime folder no longer runs out of inodes.

**Gateway, install and doctor.** `kirocrew restart` refuses to run against a
stopped installed service, a busy port names its holder and suggests `--port`,
the crash dump of a gateway that died without a clean exit is kept, and the
service `PATH` puts nvm's Node ahead of `/usr/bin`. The installer stops when
the KAS engine download is interrupted, a data home that cannot be written is
refused with one line and one another account owns is explained, and the
browser harness installs with its own pip where the gateway has none.
`kirocrew doctor` fails when the selected backend is missing kiro-cli or a
Claude component, warns instead of failing on a KAS engine the first chat will
download, and no longer fails on a missing optional voice extra or ffmpeg.
Kiro backend users are no longer told to run `aws sso login` when access is
refused.

**Memory, knowledge and artifacts.** One unreadable line in the lessons file
no longer breaks every lesson, deleting a memory entry asks first, and memory
sources are indexed again after the search index repairs itself. A knowledge
folder keeps syncing until its scan ends even when one file fails, an upload
over the size limit is refused before it is sent, a source says why it waits
in pending, and a failed confirm, rename or Sync shows an error. An SVG
artifact keeps its own styles without restyling the dashboard, and a failed
artifact move no longer leaves new folders behind.

**Channels.** Slack sends a sentence's last word before the tool card, keeps
one answer row when a linked stream rotates, and says why it is not connected
when startup turned it off. Teams posts the answer below an approval card and
keeps a replayed message as text, Telegram keeps each sender's message in
their own turn, and WhatsApp counts a quote on a voice note, sticker or video
note and says why an image could not be sent. Messages queued on a channel are
answered once a turn elsewhere ends, channel tokens are verified through the
channel's proxy, and kiro-cli's steer acknowledgement stays out of replies and
titles.

**Remote crews and pods.** A remote crew offers one ssh line that forwards
every pane port, keeps retrying a dropped tunnel for up to an hour, and waits
for its running work before it restarts. A pod boots when kiro-cli keeps its
engine in its data folder, `kirocrew pod down` waits for the whole stop, and
Windows pod tasks run at normal priority.

**Windows and the desktop app.** On Windows the gateway and spec hooks start
with no console window, a timed-out process ends with its whole tree, an
agent's processes end with its runtime, and crash dumps are found in
Crashpad's reports folder. A pending desktop update shows its release notes,
the top bar stays draggable when docked on macOS and over a scrolled chat on
Windows, and Escape ends a video's fullscreen. The Linux package installs on
distributions that renamed `libasound2` to `libasound2t64`.

**Dashboard, keyboard and languages.** Buttons across the dashboard keep
keyboard focus while their request runs, toggles and disclosure rows tell a
screen reader whether they are on or open, and hover-only row controls appear
when the keyboard reaches them. More of the dashboard is translated, counts
are pluralized and lists are joined the way each language does, and a sentence
around inline code or bold text stays whole. The `@` picker finds files in
your project's specs and steering folders, the chat composer stays above the
iPad keyboard, a proxy's 502 or 503 page shows as a temporary outage, and the
chat's path chip and Copy link do what they say.

**Built-in apps.** App pages load through the dashboard, so they work behind a
reverse proxy that asks you to sign in, an app update keeps your edits to its
agents and brings its schedules into the running scheduler, and a registry
update to an older version is refused. A pptx-maker engine whose lock file was
rewritten repairs itself.

## [0.12.0] - 2026-11-05

Bots (the new name for Mates) are now on for everyone, the agent can drive a browser you watch and take over live, and two more coding agents join the harness list. Connections, chat, the sidebar, schedules and apps pick up many small controls. Ultra Mode, Explore, Session Environments, Shared Crew and Remote dispatch arrive as previews you can switch on.

### Bots for everyone

- **Bots without a preview switch**: Mates are now called Bots in every screen, prompt and language, the Bots row in the left rail, the `/members` page and the Bot rows in the command bar are always shown, and starred Bots gather in a Bots group in the rail that you can drag to reorder.
- **A desk of its own**: each Bot keeps the chats and folders it opens in one sidebar folder named after it, and works in its own git worktree per repository, so two Bots on one repo no longer commit each other's edits.
- **Take a Bot with you**: the Bot profile card's "Export as file" writes a `.kirobot` file with an editable lessons draft, and Bots > Import from file reads it back (older `.crewjam` and `.crewmate` files still import).

### Bots that keep track of their work

- **A ledger for handed-out work**: a Bot that sends work to workers records each item in a work ledger, and its own chat gets an automatic patrol that watches it.
- **Approvals in one place**: a Bot's chat shows the approvals and questions from the sessions it started, and its roster row gets a badge.
- **A catch-up that checks**: when you return after about half an hour away, the card a Bot posts reads the live state of up to five pull requests its open questions name and lists them as pills.

### A browser you can watch and take over

- **Live view**: when the agent uses the browser, the chat shows the page live in the transcript, and you can take it over at any time.
- **Sign in without the agent seeing**: a sign-in sheet types a secret into the page for you, and nothing typed is saved.
- **Settings**: Settings > Browser controls which browser is used, the live view and its quality, and recording, and the old browser tool is gone, while browser setup no longer fails on some Python installs.

### More coding agents

- **Strands**: Settings > Agent Harness lists Strands once the Strands CLI is installed, its setup card stores the model provider keys in Settings > Secrets, and changing the model or effort in the picker relaunches it on the same session.
- **GitHub Copilot CLI**: pick it under Settings > Agent Harness (a session on any Copilot CLI release other than 1.0.100 is refused with the install command), and every harness's model picker now shows that backend's own model names.
- **KAS on its own**: choosing KAS uses your Kiro Crew sign-in, falls back to the account from `kiro-cli login`, and runs Kiro Crew's own engine when kiro-cli is missing, while `/agent`, `/context`, `/help`, `/mcp`, `/model`, `/tools` and `/usage` answer locally on the default KAS backend.

### Connections and sign-ins

- **Google Workspace**: the Connections page adds Gmail, Google Drive, Calendar, Sheets, Docs and Slides entries that use your own Google OAuth app.
- **Sign-ins that stay**: on the default KAS backend, remote MCP sign-ins such as Atlassian, Notion and Figma are kept across sessions, and `agent.kas_persist_mcp_sign_in` turns that off.
- **Start from a popular list**: the Add Skill and Add Server dialogs open on a Popular list before you type a search.

### Knowledge from your own AWS account

- **Bedrock Knowledge Bases**: under Capabilities > Knowledge > Sources, "Add Knowledge Base" registers an existing Amazon Bedrock Knowledge Base that is queried live and merged into knowledge search (each search is billed by AWS, only the gateway owner can add one, and it needs the optional `bedrock` extra).

### Settings and themes

- **Developer settings for everyone**: Developer Mode is gone, so Settings > Developer always shows Feature Previews, Logs, System, Telemetry, Storage, Memory, Config, Debug tools and Archive, and Feature Previews switches are saved on the gateway, so they follow you to every browser and the desktop app, and MCP Management now sits below the MCP Servers list on the Connections page.
- **Themes and thresholds**: "👁 Color-blind safe" and "💜 Amethyst OLED" are under Settings > Display > Theme, and Settings > Chat > Advanced > Auto-compact threshold gains a Custom option for any percent from 5 to 90.
- **Shorter Settings rows**: each row keeps one short line about its effect in view and moves the longer explanation behind its info tip, and a section's introduction now sits in a tip beside its heading.

### Chat you can handle more ways

- **Take back a steer**: a steer the running turn has not read yet can be unsent, edited in the message box or queued from its row's menu, on the Kiro CLI harness.
- **Copy what you need**: code blocks gain "Wrap lines", quotes gain "Copy quote", right-clicking an image offers "Copy image", and Settings > Chat > Transcript adds an opt-in "Copy on select".
- **Attach and read more**: iPhone HEIC photos attach from the composer and are converted to JPEG, a box you drag over an image in the file viewer can carry a comment, and "Jump to the bottom when you send" in Settings > Chat can be turned off.

### Chat that reads and drives better

- **Easier to read replies**: rendered markdown spaces paragraphs, lists and sections more clearly and tables lose the grey header fill, all following the chat font size setting.
- **Keys and slash helpers**: Cmd+O (Ctrl+O on Windows and Linux) pops the current session out to its own window, Tab fills the message box with the first follow-up option, typing `/workflow ` opens a menu of your saved workflows, Up-arrow recalls a prompt whose send never reached the transcript, and the dock terminal can search its scrollback and go fullscreen with Cmd+F on macOS and Ctrl+Shift+F on Linux and Windows.
- **Session messages as cards**: a message one session sends to another shows as a card naming the sender, with a link to open that session, and the sender's chat shows a "Sent to @name" card once the message is delivered.

### A sidebar that sorts itself

- **Session menu**: every session row's menu adds "Copy session ID" and "Reference in chat", and once you have a folder, "Move to folder" ends with "New folder" to create and move in one step.
- **Group and filter**: the sidebar Filter menu adds "Group by kind" and a "Not in progress" row, and "Clean up sessions" adds 14 and 30 day windows.
- **Color and tabs**: a session's color now tints its chat header, the Categorical palette under Settings > Display > Sidebar gives twelve fixed hues, and session tabs drag to reorder.

### Pick up where you left off

- **Resume them all**: while sessions are interrupted by a restart or sleep, the sidebar search dock shows "N interrupted sessions" with a "Resume N sessions" button.
- **Pin a folder**: a folder's header menu adds Pin folder, which keeps its sessions (subfolders included) listed under the status chips, tag chips and folder checkboxes.
- **Start again from the first message**: the session header menu's Initial prompt submenu shows and copies the first message, or drafts a new session from it on the same agent, project and folder.

### Files and paths

- **Upload to the Files panel**: drag files onto the panel or use Upload files to add new files to the folder it shows, within the usual extension and size limits.
- **Show hidden files**: a toggle in the Files rail header lists dot-files such as `.env`, even when git ignores them, and remembers your choice in that browser.
- **Relative paths work**: paths in diffs, tool calls and replies open against the chat's project directory.

### Notifications that reach you

- **Push when closed**: Settings > Notifications > Push notifications > "Notify me even when Kiro Crew is closed" delivers to an installed PWA, including iOS after Add to Home Screen.
- **Your own sounds**: Settings > Notifications > Custom sounds takes a short MP3, WAV or OGG file for any category.
- **Missed approvals**: an approval that expires unanswered leaves a bell note naming the tool, a chat that stops on an error you must act on leaves a "Chat errors" bell entry linking to it, and on phones the live banner swipes away.

### Slack and other channels

- **Slack code channels**: with `slack.code_channels` on (it is off by default, and needs your workspace's Slack code channels feature, an updated app manifest and a reinstall), mentioning Kiro Crew in a thread with multi-step work opens a code channel backed by a dashboard session that you can stop with its button or `!stop`.
- **Feishu commands**: Feishu gains `/stop` (alias `/cancel`) and `/help`, like the other channels.
- **Discord choices**: pressing a long choice answers with its full text instead of the cut label.

### Hooks and what agents can do

- **Your hook files on KAS**: the hook files in your Kiro hooks folder now run on KAS turns as they do on the Kiro CLI engine, a pre-tool hook that exits with 2 blocks the tool, and script hooks saved on the Hooks page also run on messaging channel turns and in 1:1 Slack DMs with the bot.
- **Reveal a removed credential**: when redaction removes a credential from a reply, the owner can Show, Copy or Hide it in the reply, and every reveal is audited.
- **Refuse guessed writes**: setting `hooks.batch_write_guard` refuses a write sent in the same parallel batch as a read, because its arguments would be guesses, and it is off by default.

### Schedules and apps

- **Quieter failures**: the job dialog's "Send the failure message after N failures in a row" (and `kirocrew cron add --alert-after N`) rings only the bell for earlier failures, and a run the security gate partly refused shows "Partial" (creating a job over the REST API now keeps the limits you send).
- **More ways to say when**: one-shot times for `kirocrew cron add --at` accept days and weeks ("in 2 days", "in 1 week"), a cron job with no zone follows the default time zone setting, which is the computer's current zone shown as "Local" in the job form (or "Local (zone not detected, runs in UTC)"), and `kirocrew cron add --project-path <dir>` runs the job's agent session in that directory so the repo's steering files load.
- **Apps in their own window**: an app page's "Pop out app to its own window" control opens it separately, right-clicking an app row in the sidebar opens Details or Unpin with an update badge, and Apps > Library lists enabled apps first.

### Apps that reach into chat

- **Rows in the + menu**: an installed app can add up to two rows to the composer's + menu that open a popover and hand text back into the empty composer.
- **A row on one message**: an installed app that declares a message action adds a row to a finished chat message's More menu, and the owner approves which messages it may receive.
- **Selected text**: an installed, approved app can add items to the button on the toolbar that appears when you select chat text.

### Desktop and command line

- **Desktop app**: Settings > Display > View > Desktop app turns off "Keep running in the background after closing the window", and `kirocrew://chat?sid=<key>` or `kirocrew open` opens a session in the desktop app.
- **Phone sign-in**: the session-expired banner can scan the sign-in QR with the phone camera in the page, and Connect your phone shows a QR for any external address.
- **Update an app from a folder**: `kirocrew app update <name> --source <dir>` updates an installed app from another directory and remembers it as the app's source, and the command now prints how many agents and skills it re-registered.

### Updates and scripts

- **Safer updates**: if the dashboard build fails, an update stops before restarting and tells you why, every update path installs the KAS engine the release pins, `kirocrew doctor` names the installed and needed engine versions, and a second gateway started while the first is still booting no longer shuts it down.
- **Scripts can trust exit codes**: `kirocrew knowledge stats` and `dedup`, `kirocrew app`, `agent` and `workspace` with a missing or unknown sub-action, and `cron update` with nothing to write now exit non-zero.
- **Platform touches**: the Linux AppImage adds its own launcher entry and icons the first time it starts, a Windows desktop build with managed updates shows a "Kiro Crew update ready" notice at shutdown, and the installers say so when a host cannot run the built-in KAS engine instead of telling you to retry.

### Lighter and faster

The dashboard stays responsive while many sessions stream, the gateway no longer stalls on file reads, and boot is faster. The first message in a new chat starts sooner, the Skills page, the model picker and the session documents list load faster, and tabs stop re-reading the Older Sessions list at the end of every turn. Memory use drops by about 110 MiB from the entity graph and more from a capped transcript cache, and Linux arm64 embeddings run about five times faster.

### Previews you can turn on in Settings > Developer > Feature Previews (Preview)

- **Ultra Mode**: the "Ultra Mode" chip on a new chat, or on an ongoing plain chat, runs it on a conductor that hands each task to its own worker chat, and the side panel's Board tab shows the crew by what needs you, stalled or running, with a catch-up message when you come back.
- **Explore**: the "Explore" pill in the top bar opens one panel that lists features you have tried and not yet tried and is the only place feature videos show, and a new chat shows a "Try today" card; once the preview is on, turn both off with the Explore row in Settings > Display.
- **Agent harness per Bot**: a Bot's profile gains an "Agent harness" row, so one Bot can run on Claude Code while the rest stay on KAS.

### More previews you can turn on (Preview)

- **Session Environments**: Settings > Session Environments connects Coder, Fly.io Sprites or boxd workspaces, with an environment chip in the composer and a remote Files panel, Git panel and terminal; the gateway also needs `KIROCREW_DEV_MODE` set.
- **Shared Crew**: the Shared Crew card (owner only, applied after a gateway restart) turns on People, where a two-step card shares this machine over Tailscale and copies an invite message, and teammates appear from your Tailscale peers.
- **Remote dispatch**: the Remote dispatch switch lets an Ultra Mode chat run tasks on machines connected under Remote Crew, and a task whose machine stays unreachable for 30 minutes is released and shown as due for redispatch, which you start with a new message.

### Notable fixes

**Chat and sessions.** A message sent while nothing is running is queued instead of leaving the chat stuck on thinking, a reply keeps its footer however the turn ends, regenerate that ends empty keeps the previous reply, a message sent while a session is still starting joins that start, and sessions with only sub-agents running stay under the In progress filter. On the default KAS backend, a hung MCP tool call is judged by its own server's activity instead of the engine's background work, turns are recorded with the model they ran on (an Auto turn is named in the reply footer), the wait countdown and its End button now show, and a restored chat keeps MCP servers whose `env` uses a `${NAME}` reference. Page shortcuts no longer act behind the open command bar, a session with no title yet is named "Untitled session", the @-mention file picker no longer shows the previous project's files after you switch chats, a failed workflow counts as blocked in the Command Center for 24 hours and then shows as stopped, and continuing a sub-agent that was started without a project directory works.

**Bots and channels.** Bots you created are listed even with an empty chat, and a Bot stays silent when it has nothing to say. Slack replies post only the final answer, Slack Socket Mode works behind a SOCKS proxy, the Atlassian connection's Jira and Confluence tools work again, and a sub-agent's finished report is no longer sent twice to a channel conversation whose first attempt timed out. A Bot bound to a shared agent spec starts on Kiro CLI even when the spec lists a tool your policy denies, and a Bot whose template allows an MCP server that is also in your own MCP config starts workers again instead of refusing every one.

**Schedules, memory and desktop.** A cron's wall-clock time holds across a daylight saving change, and a memory backup folder with an extra file no longer deletes real backups. Memory search finds markdown you edited directly on disk, an update you put off is never installed behind your back, fewer ordinary commands are wrongly denied, and an agent adding a schedule into a folder that does not exist yet creates the folder instead of failing. The job form's schedule fields and the Vector Memory card's text boxes now have labels, a selected weekday is announced as pressed, screen readers hear whether cron run history rows, review comment collapse buttons and Knowledge file groups are open, and one corrupt line in a job's run history no longer breaks the history pages.

**Your files stay put.** A settings or data file that cannot be read is kept aside instead of being overwritten with defaults, including the notifications, tips, folders, pins, tags, global MCP list and meeting task files. Files saved with a leading byte order mark by some Windows editors load again, and `kirocrew setup` leaves a global MCP list that is not valid UTF-8 untouched instead of stopping with an error.

**Windows and Linux.** On Windows the gateway no longer freezes on slow process starts, Claude Code starts reliably, and files saved while another program holds them are retried. On Linux the background service finds Node versions installed by mise, and the installer raises a distro Node below the supported floor.

**Sign-in and tools.** A Builder ID sign-in made in Kiro Crew works for model calls and shows its email and type in the account panel, and a hook naming one MCP tool asks only for that tool. `kirocrew doctor` stops asking for Node on the bundled KAS route and accepts a standalone kiro-cli 3.0.0 install, a mistake in the security policy file prints one clear line with a doctor hint instead of a traceback, the Task Runner page runs one action per run at a time, and skills that a second package also ships are found again. A stdio MCP server whose command or environment value uses `${HOME}` now starts instead of timing out, and with Kiro CLI 3.0.0 a usage-limit error shows the provider's own sentence and a temporarily unavailable model is retried again.

**Apps.** In an app's embedded chat, a message the app's page posts to the chat shows at once instead of after the next refresh, and the message box keeps keyboard focus after you send.

**Security.** This release includes several security hardening fixes, covering deny rules that could be overridden for a whole session, governance for cron and unattended runs, Salesforce sign-in endpoints, redaction rules, command allow-list parsing and app registry cloning.

## [0.11.1] - 2026-10-31

A hot patch for 0.11.0: memory stays fast and intact under load, the KAS
engine follows your agent specs the way kiro-cli does, and a set of security,
chat and desktop fixes lands.

### Notable fixes

**Memory.** Reading memory no longer waits behind a write, a busy memory pool
ends a turn with a retryable error instead of leaving it waiting, and the
first replies after a restart start sooner. The memory database keeps its
write log when another process closes it, so recent memories are no longer
lost, and the startup prefetch can no longer let the memory index be
corrupted.

**KAS engine.** KAS auto-approves the built-in tools a spec grants once Crew's
own checks pass, honors a spec's allowed shell commands at the gate and
refuses the rest when the spec denies by default, refuses a file write outside
a deny-by-default spec's allowed paths, and mounts web search under the name
the engine expects. Agent spec hooks block a tool only on exit code 2, as on
kiro-cli, an MCP server gets its boolean env flags but never its secrets, and
a relative prompt file may use `..` as on kiro-cli. A resumed KAS session
replays its history when no turns come back.

**Chat and settings.** File changes from kiro-cli v3 write tools show in the
transcript again, each background tool approval gets its own id so one answer
no longer settles another, and kiro-cli's read-only file searches are approved
after the safety checks. A workflow run that stored an infinite or not-a-number
value opens again, Settings refuses a save that `config.local.json` would
override, and a schedule's time label keeps its wall-clock hour across a
daylight saving change. Background work such as the live crew log, knowledge
ingest and sub-agent events now runs to the end instead of stopping without a
word.

**Security.** The shell reader finds a `-c` script placed after options and
redirections, and every agent process counts as an agent in the cloud guard
for human-only actions. A deny rule that wrongly refused commands such as
`find -type f` and `od -tx1` as a curl upload is removed. The local decision
models install a `filelock` with its published advisory fixed.

**Desktop and CLI.** The one-line and `install.sh` installers download Crew's
built-in KAS engine by default (`--no-kas` skips it), `kirocrew restart` says
when another gateway still serves the port, and `kirocrew stop` and `kirocrew
restart` refuse a gateway the desktop app supervises. Quitting the desktop app
while it starts no longer leaves a gateway running behind it, and Windows
recovery retries a failed network check before it gives up. A new terminal
stays above the iPhone keyboard, a working icon in the Crew stack blinks and
sits flush, and a host-wide out-of-memory kill is no longer blamed on a single
sandbox limit.

## [0.11.0] - 2026-10-24

Mates (a working name, final name TBD) become teammates with a setup of their
own: each one gets its own configuration, a conductor that works with you and a
worker that does the hands-on part, and "crewmate" now reads "Mate" wherever you
see it. New installs
start on the KAS engine, which no longer needs kiro-cli, and chat gains Escape
to stop, a manual sidebar order and forks from the message menu. The Schedule
form sets time and failure limits per job, long chats stream lighter, and a long
list of security and platform fixes lands.

### Mates with a conductor and a worker of their own (name TBD)

- **Mate 2.0**: every mate owns an agent file under `~/.kiro/mates/agents/`,
  talks to you through a conductor chat that keeps its notes, and hands hands-on
  work to a worker session that follows its Profile and gets its skills;
  existing mates move over once at startup, with a notice saying what changed.
- **Workers that come back**: a conductor can message an archived worker and
  revive it first, a worker's report wakes its mate after a restart, and a
  worker tab marks a released worker.
- **Say Mate**: the Mates page, roster, dialogs, settings rows and chat header
  now say Mate where they said crewmate, and the translations follow.
- **Check-ins and imports**: an opt-in Heartbeat check-in on the Goals tab wakes
  a mate every 30, 60, 120 or 240 minutes, the Profile shows monitor status, and
  one mate can be imported from a `.crewmate` file.
- **Pages a mate writes**: a mate builds and themes its own Dashboard page,
  which goes live on apply with one call to roll back; it can look at its page
  as a PNG, keep progress on the page instead of in chat, show its worker
  sessions there and send its weekly report as a printable page.
- **Tools on request (preview)**: with a mate's own preview switched on, off by
  default, it can find tools its worker lacks and request them through a card.
- **Easier to follow**: reopening a mate's chat lands on the last message you
  read, older history loads as you scroll up, your message is steered into the
  running turn and answered promptly, and a mate's direct message posts a
  notification.

### Chat you can stop, fork and read

- **Stop and switch mid-turn**: Escape in the composer stops the running turn, a
  model picked while a reply streams takes effect at the turn boundary instead
  of failing, and Optimize prompt works while a turn runs and can be cancelled.
- **Fork from the message menu**: with Tail-only Fork on, a message's menu
  offers Fork with later messages only and Fork with earlier messages.
- **Small conveniences**: the message right-click menu adds Open link in new
  tab, and Tab and Shift+Tab indent and outdent list lines in the composer.
- **Clearer transcripts**: a row tells you when the agent saves a lesson and
  links to Review lessons, image reads show thumbnails of what they looked at,
  consecutive edits to one file merge into one row, every mid-conversation
  session reset is marked, and a reply cut off by compaction continues.
- **Tabs and side panel**: Settings → Chat → Sessions can open sidebar sessions
  in their own session tab, and Settings → Chat → Side panel gains Keep Side
  Panel Open and Pin Summary in Side Panel.
- **Files, Git and comments**: the Git tab lists every repo a chat works in, a
  folder the file tree cuts off opens in its own folder tab, code blocks in
  artifacts take line-anchored comments, and a mate's side panel documents take
  inline comments.

### A sidebar, search and notifications that keep up

- **Your own order**: dropping a session between two unpinned rows switches the
  sort to Manual and offers Sorted by hand with Undo, Alt+Up and Alt+Down move a
  focused row, and the order and sort choice live on the gateway so every
  browser shows the same list.
- **Broadcast and defaults**: the sidebar's Broadcast message sends one message
  to many sessions, Settings → Chat names a Default Sidebar Folder for New
  Chats, and the pinned band is labeled while a tag filter narrows the list.
- **Search**: a `title:` prefix limits a session search to titles, and Chinese
  queries are split into words instead of single characters.
- **Notifications**: notes stack by sender and clear by group, Fix with Crew
  opens a new chat pre-filled with the notification and a request for next
  steps, and a note an agent publishes links back to its session.

### Schedules and the command line

- **Limits per job**: the Schedule job form sets a run time limit and an
  auto-pause limit (0 means never), the board says when a job is in failure
  backoff, and a Runs as switch picks Custom agent or Mate, with a mate's jobs
  listed as Mate with a by-mate filter; an `app.json` cron can set
  `strict_schedule` to start on the minute.
- **Command line**: `kirocrew spawn run` takes `--model`, `--agent` and
  `--crew`, `kirocrew agent create` and `update` take `--model`,
  `kirocrew cron add` and `update` take `--auto-pause-after`, and a chat
  permission prompt accepts a typed reply; `spawn_run` tasks can carry a short
  label.

### Voice and themes

- **Voice**: a setting picks the Text-to-Speech language, Settings → Voice →
  Fine-tuning can send a dictation when you deliberately stop it, voice settings
  answer "Is my audio kept?" for the chosen provider, and Read aloud speaks on
  your device when the gateway host cannot.
- **Themes**: Nu Disco joins the built-in themes, the Create Theme dialog gains
  a Paste CSS tab with a copyable design prompt for an AI, overlays can draw
  behind content, and installed packs can replace the welcome-screen ghost.

### KAS by default, more from every backend

- **KAS first**: new installs with no saved harness choice start on KAS, listed
  before Kiro CLI and shown as Kiro Agent with each harness's logo; an explicit
  Kiro CLI choice is kept.
- **No kiro-cli needed**: the desktop app ships the pinned KAS engine,
  `install.sh` can fetch it, the app stops bundling kiro-cli and detects your
  own install, credit usage is read from Crew's sign-in, and the engine switch
  now sits in Settings → Developer → Feature Previews.
- **MCP on KAS**: elicitation requests from MCP servers are now answered, an MCP
  change applies to a live session in place instead of resetting every chat, and
  `agent.kas_persist_mcp_sign_in`, off by default, keeps remote MCP sign-ins
  across sessions.
- **Other backends**: a running pi turn can be steered, pi member threads get
  the mate panel, opencode takes a message added to a running turn, Side Chat
  runs read-only tools on the DeepSeek harness, and Kiro side chats refuse
  credential paths.
- **Models and usage**: Opus 5.5, Sonnet 5.5, Fable 5.1 and MiniMax windows are
  registered, and the Usage tab no longer shows estimated kiro-cli tokens.

### Remote sessions, apps and skills

- **Coder workspaces**: a chat can run its workspace on a Coder workspace while
  the agent engine stays on the gateway, with files, a terminal, a Settings card
  and a composer chip.
- **More sources**: Bitbucket Server pull requests read through
  `dashboard.bitbucket_server_hosts`, Azure DevOps watches wake on edited review
  comments, and first-run and Settings import can read an Amazon Quick setup.
- **Apps**: an installed app learns when a newer version is published, the store
  offers updates for external-registry apps, the install consent gate shows a
  community registry's review tier, and ChatEmbed hosts can hide parts of the
  chat and show a stop button.
- **Living UI skill**: a built-in `living-ui` skill teaches agents how motion,
  focus and readouts should behave in widgets and Dashboard pages, with a
  preview harness and a gallery example.

### Lighter and faster

- **Smoother streaming**: a streaming reply re-parses only its last paragraph,
  background sessions notify the page once per frame, and settled rows no longer
  redraw on every chunk.
- **Quicker starts**: a new chat's memory lookup runs beside session startup,
  the prompt leaves out the Browser section when browsing is not set up, skills
  a turn cannot use are not injected, Crew's own MCP servers load less at start,
  and cold searches share one scoring pass.

### Notable fixes

**Chat and sessions.** A new chat, fork or import stays open when an older
session list arrives late, Back during a new chat returns to the session you
left, the composer draft survives a memory mode switch, a staged @mention
deletes whole, a throttled turn is re-sent with one copy of the prompt, and a
Claude seat usage limit is reported as a limit, not retried as throttling. A
side conversation comes back after a reload.

**Channels.** Slack mirrors a turn's whole reply to a linked thread, clears its
working status on cancel and uploads inline images from the session's own
folder, the Slack App Home cron list honors each job's timezone, Telegram stops
re-announcing a held message, and Weixin keeps its QR-signed token after
reconnecting.

**Schedules.** A cron mutation whose save fails is rolled back, a run that hits
its deadline raises an alert, and chat and schedules keep working on a host with
no timezone data.

**Desktop and updates.** The system-wide summon hotkey is opt-in on new
installs, the updater installs the newest build instead of a superseded download
and honors proxy settings, macOS Back and Forward swipes walk history, and the
macOS updater no longer crashes on updates above 1 GiB.

**Security and access.** Shell expansion no longer slips past the cloud metadata
denial, `rm -rf` of root or home is denied in its common spellings, a remote MCP
probe URL is vetted for SSRF, the CLI proves the gateway peer before sending the
local secret, the owner gate covers session history, knowledge reads and task
actions, mate records live in a gateway-only directory, and each harness's own
permission files are write-protected. A split AWS key pair or a cut link in a
stream is redacted as one piece, and certifi is updated for an advisory.

## [0.10.0] - 2026-10-15

Crewmates (a working name, final name TBD) start to plan with you: Mate greets
a new user, goals carry milestones and check-ins, and a crewmate proposes
changes you confirm as cards. Dashboards
leave preview for everyone and a crewmate can write its own page, while chat,
the sidebar and every backend get faster ways to move, steer and recover.

### Crewmates that plan with you (Preview, name TBD)

- **Meet Mate**: with Settings → Developer → Feature Previews → Crewmates on,
  your first visit to the Crewmates page opens Mate, a first crewmate that
  explains what crewmates do and lets you give it a name, and New crewmate opens
  as one card in a window over the chat.
- **Goals with milestones**: a crewmate keeps its goals with linked milestones,
  offers check-ins and reports as cards you confirm, and keeps your draft when
  you edit, remove or undo a goal.
- **Changes you confirm**: a crewmate proposes changes as cards you accept,
  updates its own name and description from its chat, points you to the
  control on your screen, and gets a workspace of its own when it is created.

### Dashboards for everyone

- **Out of preview**: the Dashboard tab no longer needs a Feature Preview, a
  main session's side panel shows a dashboard of its own, and Automatic cards
  for all sessions moves to its own card under Settings → Developer, still off
  by default.
- **Pages a crewmate writes**: a crewmate composes its own page with the
  `dashboard` skill, starting from a gallery, and you keep or discard the staged
  page from the Dashboard tab.
- **Your own pages, better defaults**: pages you put in
  `~/.kiro/crew/panel-templates/` are offered beside the shipped ones, a
  conductor opens on its board, a crewmate's default page shows what it
  published, and the built-in pages follow your UI language.

### Agents that lead and hand off

- **A team lead agent**: `kirocrew-team-lead` ships as a default agent that
  splits a goal into work items, opens a session for each, and does the small
  ones itself.
- **Pick the backend per task**: `spawn_run` takes a backend for each task, and
  the Subagents card lists every tool call a sub-agent makes.
- **Questions that wait for you**: an agent's question card now waits for your
  answers and hands them back to the agent, never as a message in your name.

### A chat you move through faster

- **Copy a reply your way**: a reply's right-click menu offers Copy as rich
  text, which pastes into Outlook or Word with headings, lists and tables
  intact, beside Copy as Markdown.
- **Jump between prompts**: Alt+Up and Alt+Down step through the open chat's
  prompts, and a file the agent names shows as an Open file chip under its
  reply.
- **Less to scroll**: a running turn shows only its last five activity rows,
  Settings → Chat → Transcript → Tool calls start expanded opens tool rows when
  you want them, and the session menu's Export as readable Markdown saves a
  transcript a person can read.

### Turns that finish

- **Time limits you set**: Settings → Chat → Advanced → Turn Time Limit
  (seconds) sets how long a turn may run, and the timeout card lets one session
  run under its own limit.
- **Ride out a dropped connection**: a short network drop to the model provider
  is waited out instead of failing the turn.
- **No endless retries**: a conversation too full to continue offers a fresh
  session instead of retrying.

### More from every backend

- **Steer, effort and compaction**: a message sent while a Claude Code or goose
  turn runs is steered into that turn, the reasoning effort control reaches
  goose and opencode, and a manual `/compact` works on KAS and pi.
- **KAS without kiro-cli**: Settings → Agent Harness → Use the built-in KAS
  engine, off by default, installs and runs KAS from an engine build pinned to
  this release, so kiro-cli no longer needs to be installed for it.
- **Side Chat that can look**: Side Chat runs read-only tools on Claude Code,
  goose and KAS, and pi sessions get Crew's MCP servers.

### A sidebar that shows what is busy

- **Filter by model**: the sidebar filter menu gains Filter by model, with a
  session count per model and a Hide sessions on these models row.
- **See what is working**: a pulsing dot leads the name of a working session,
  and a crew's group header counts the chats waiting on an approval, an answer,
  or still working.
- **Crew folders and full titles**: a crew's own folders show inside its crew
  group, and Settings → Chat → Sessions → Show Full Titles While Scrolling keeps
  long titles readable.

### Settings for proxies, profiles and trust

- **Variables for every agent**: `agent.env` sets variables such as
  `HTTPS_PROXY` or `NODE_EXTRA_CA_CERTS` for every agent process, and
  `aws.project_profiles` starts a session with the AWS profile mapped to its
  project folder.
- **Trust that expires**: the chat approval prompt offers this command, or every
  command of its kind, for an hour or for the rest of today, beside the grant for
  the session.
- **More hosts and secrets**: `dashboard.github_hosts` adds GitHub Enterprise
  hosts, channel tokens accept `secret://` references and store new ones in the
  vault, and `agent.model_context_tokens` declares the context window a model is
  served with.

### Memory you control

- **Forget on purpose**: `kirocrew memory forget` removes a memory, and the
  Memory page shows where each lesson came from.
- **Switches for what is kept**: `memory.writes_enabled` and
  `memory.lesson_extraction_enabled` turn off memory writes and lesson
  extraction.
- **Move only your memory**: Settings → Import / Export offers Export memory
  only and Import memory only, and a crew config export can carry its agent
  templates with their secrets replaced.

### Remote crews

- **A crew on a Lambda MicroVM**: a `microvm` block in `cloud.json` adds a lane
  that runs a crew in an AWS Lambda MicroVM billed per second, with a one hour
  default lifetime after which its home is gone.
- **Keep crews in step**: the Remote Crew row and the crew window header show
  when a crew runs an older build and offer to update it, and the owner can
  disable one remote crew.

### Usage, voice and sounds

- **Spend over time**: the Usage tab's Overview gains a Spend over time
  (credits) chart stacked by channel, agent, model or week, and Developer →
  Telemetry gets one time window for every card.
- **Voice**: `stt.transcribe_languages` lets Amazon Transcribe detect two to five
  languages in one stream, a sound plays when dictation stops on its own, and a
  bar above the composer offers Stop reading while a reply is read aloud.
- **Your own sounds**: Settings → Notifications → Custom sounds adds named tones
  you can test before you save them, and a crewmate's notifications show its
  avatar.

### Issue Radar

- **CI failures on your pull requests**: Issue Radar can alert you when CI fails
  on your own pull requests, with a CI runs tab and a per-repository switch.
- **GitLab groups**: following a GitLab group now brings its review requests
  from every subgroup, new projects included.

### Lighter and faster

- **Less memory**: the embedding model unloads after an hour idle
  (`memory.embedding_idle_evict_secs`), and the gateway holds far less memory on
  hosts with many cores.
- **Faster reads**: Knowledge search returns in about a fifth of the time, and
  long sessions render warm instead of re-checking every message.
- **Faster tools**: Crew's own MCP servers start faster and answer a finished
  tool at once.

### Notable fixes

**Chat and sessions.** A send made while a page is loading or a Stop is settling
is kept, a scrolled-up reader stays in place while a reply streams (and Firefox
stays pinned to the bottom when you are not scrolled up), and the
composer goes idle when a turn ends without a closing signal. `/clear` works on
KAS, codex, opencode, pi and deepseek, and editing a message on Claude Code forks
its conversation.

**Channels.** Slack, Telegram and Discord never post a reply twice after a
disconnect, and they mark a reply part that could not be delivered. A Feishu
group message is served only when it mentions the bot, and Slack follows a new
default agent without a gateway restart.

**Schedules.** A one-shot cron that fails, times out or is cancelled is kept and
parked instead of lost, a spring-forward time runs once, and each agent cron run
checks the Kiro sign-in first. Cron store writes survive a crash.

**Windows.** Store writes retry a rename that Windows briefly holds, a host sleep
is no longer read as a dead gateway, and MCP servers answer pings while a tool
runs.

**Security and access.** Git is no longer auto-approved as a read-only shell
command, a trust grant for a program no longer covers a write redirect, and the
desktop app keeps the dashboard token out of its logs. The gateway refuses to
start on a truncated signing key, and webapp previews run without `unsafe-eval`.

## [0.9.0] - 2026-10-09

Crewmates (a working name, final name TBD) become colleagues you can check on
at a glance. Opening one greets you
with where its work stands, a profile card holds its permission, model and
schedules, and in preview each crewmate gets a dashboard page read from its own
record. The composer warns before a prompt outgrows the model, the sidebar hides
and tidies what you do not need, remote crews open as live windows onto the
other machine, and the Usage tab estimates Kiro tokens and the day your credits
run out.

### Crewmates you can read at a glance (name TBD)

- **A crewmate greets you on open**: opening a crewmate on the Crewmates page
  shows a card with its goal, what is finished, running or waiting on you and
  one next step, or after six idle hours the goals it left open and its recent
  sessions, without spending a chat turn.
- **A profile behind the name**: the pill at the top of a crewmate's thread says
  what it is doing now and opens a Profile card with its memory, workspace and
  notes, its own Permission, Model and Reasoning effort, a Schedules tab for
  what wakes it and a Sessions tab for the work it drives.
- **Switch crewmates from the header**: with a thread open the roster folds
  into a switcher of faces in the thread header, whose Show the full roster
  action brings the column back, and the roster lists only crewmates you
  created, chatted with, starred or set as the default.

### A dashboard for every crewmate (Preview, name TBD)

- **Twelve pages to choose from**: with Settings → Developer → Feature Previews
  → Dynamic Dashboard on, a crewmate's side panel opens a Dashboard tab that
  shows a project report by default, and you ask the crewmate in chat for
  another shipped page such as a standup, a roadmap or a kanban of its work.
- **Numbers from the record**: every figure is read from the crewmate's crew
  log, a cost nobody measured shows a dash rather than 0, and a value the
  crewmate wrote itself is tagged crewmate wrote this.
- **Cards for every session**: the same preview adds a status row above the
  composer and an All Dashboards page, and its Automatic cards for all sessions
  switch keeps a summary of each session's recent work and next steps.

### A composer that knows its limits

- **Context window warning**: the composer warns when a prompt nears or passes
  the model's context window, and a send over the limit is held until you send
  it a second time.
- **Style Markdown While Typing**: Settings → Chat → Composer draws bold,
  italic, strikethrough and inline code as you type and continues a list on
  the next line; it is off by default because it switches to a rich-text input
  that is still in beta.
- **Faster ways in**: drag a file or folder row from the Files tab onto the
  composer to mention it where you drop it, press Cmd+Up or Ctrl+Up to edit
  your last message, and type `! <command>` to review and run a shell command
  in the session's workspace.

### Messages you can quote, widen and hand off

- **Quote a message**: hover a message and choose Quote, or right-click it, to
  carry the whole message into your next send as a quote card that jumps back
  to the original.
- **Widen a table**: a table in a reply gets a Widen toggle that spreads it into
  the pane's spare width, and its columns drag wider or narrower from the edge
  of each header cell.
- **Add to main chat**: a settled Side Chat answer offers Add to main chat,
  which puts the answer in the main composer for you to send, and a hung side
  turn can now be stopped.

### A sidebar that keeps up

- **Hide by status, pause your filters**: the filter menu hides Unread, In
  progress or Pinned sessions with an eye-slash button, Pause all filters lifts
  every status chip at once, and a pinned session stays in view while a tag or
  status filter narrows the rest.
- **Folders that tidy themselves**: the sidebar header's menu offers Clean up
  empty folders with a list of what goes first, clicking an open folder's
  connector line collapses it, and a folder path written in chat becomes a chip
  that reveals the folder.
- **Titles and unread marks that help**: a session's row menu offers
  Regenerate title, and Settings → Notifications → Alerts → Mark sessions unread
  only when they need you marks a background session unread only when its agent
  finishes or waits on you.

### Remote crews as live windows (Preview)

- **A window onto the other machine**: with Settings → Developer → Feature
  Previews → Remote crew sessions on, a peer crew's session opens as a window
  onto that crew's own transcript, running state and approvals, and New chat on
  crew creates the session on the peer, so nothing is stored on this machine.
- **Grouped per machine**: the Sessions list puts Local first, then one
  collapsible group per crew with an online, reconnecting, error or offline
  badge.
- **Old relay chats stay readable**: a chat an older build ran on a peer
  through the retired turn relay opens read-only.

### Channels that follow your sessions

- **Slack threads for new sessions**: Settings → Channels → Slack → Connect new
  sessions to Slack automatically gives every new dashboard session a thread in
  your direct message with the bot on its first message.
- **Telegram topics and proxies**: Telegram serves each forum topic in a private
  chat as its own session, and `TELEGRAM_API_BASE_URL` routes the Bot API
  through a reverse proxy where the public host is blocked.
- **A busy session queues instead of refusing**: a Telegram or Teams message
  that reaches a session mid-turn is steered into the turn or queued, and the
  conversation says which.

### Usage you can plan by

- **Estimated tokens for Kiro**: the Usage tab gains an Estimated Tokens card
  and an Est. tokens column in Daily History, because Kiro CLI reports credits
  but no token counts.
- **When your credits run out**: the Kiro Account modal says under its meter
  whether your credits last until the reset or, at your current pace, the day
  they run out.
- **Credits on more surfaces**: a subagent run reports its credits beside its
  elapsed time, and a cron run's result carries the same usage footer as a chat
  turn.

### Schedules, memory and the CLI

- **Hand a failed run to the agent**: an expanded failed or timed-out run in a
  job's history on the Schedule page carries a button that opens a chat with
  that run's trace.
- **Restore a memory**: the memory records editor offers Restore an earlier
  version with a Now and After restoring preview, and
  `kirocrew memory create-store` creates a declared store.
- **CLI and export additions**: `kirocrew cron add --managed-by` lets a tool own
  a cron by key, `kirocrew cloud launch` takes `--ami` and `--extra-packages`,
  and Settings → Import / Export can include persistent chat history in an
  export.

### Desktop, terminal and voice

- **Terminal settings and keys**: Settings → Display → Terminal gains Cursor
  style and Reuse the current terminal, Ctrl+` toggles the terminal and
  Ctrl+Shift+` adds one, and a tab closes when its shell exits.
- **Copy images, open decks**: copy an image to the clipboard from the image
  viewer or the desktop app's right-click menu, and a PowerPoint deck opened in
  the side panel renders as slides when LibreOffice is on the gateway host.
- **Voice on your terms**: Settings → Voice gains a Use a key to start
  dictation switch, a microphone level test and a Custom vocabulary list for
  Amazon Transcribe.

### Look, layout and defaults

- **Translucent panels are opt-in**: Settings → Display → View → Translucent
  panels shows the top bar, the message box and the search fields as frosted
  glass, and solid cards are the default.
- **Settings that moved**: Agent Capabilities is now Customize, Subagent
  Settings and Warm Pool move to Settings → Agent Harness, Settings → Chat →
  Advanced → Compaction Time Limit (seconds) is editable, and Settings →
  Display → Zoom takes an exact percent.
- **Quieter by default**: a new install starts Settings → Chat → Transcript →
  Response Verbosity at Answer only, the Ultra level is retired, Settings → Chat
  → Sessions → Dim Inactive Panes can be turned off, and the project picker
  gains a Favorites tab.

### Notable fixes

**Chat and sessions.** A channel, cron or subagent turn whose backend lost its
session reloads it instead of failing, queued messages survive a recycling
reset, and a stalled sub-agent no longer holds back your messages. Closing a
busy session from the sidebar asks first, and Back and Forward keep working
after a session closes. On Windows, a briefly locked file no longer wipes the
saved context readings of your other tabs.

**Windows and installs.** The Windows command line is read as UTF-8, `.env`
files and Claude project settings saved with a byte order mark read correctly,
and one-shot Kiro CLI calls no longer open a console window. The
installer shows live progress, a Windows installer exit 17 names its cause, and
an update verifies a rebuilt environment before it drops the backup.

**Security and access.** Every built-in app's write routes accept only the
dashboard owner, data-home files are created readable by you alone, and agent
specs that carry projected secrets are written owner-only. An untrusted
checkout's agent spec hooks no longer reach the turn loop, config-defined git
hooks are disabled for host-side git, and the dashboard serves its fonts
locally.

**Updates and agents.** The dashboard's Update and `kirocrew update` no longer
fail with "could not fetch latest-cli.json" when they download a new version. A
crewmate (a working name, final name TBD) whose template uses a name the KAS
engine reserves, such as `default`,
now runs on KAS instead of being refused, and a tool that waits no longer holds
up the other tools of its session.

## [0.8.0] - 2026-10-08

Kiro Crew spends less of your attention. A monitoring loop now screens what it
finds and wakes you only for a tick that needs a decision, a removed credential
explains itself instead of leaving a blank, and a fresh desktop install runs the
agent after sign-in alone because it carries its own agent CLI. Folders can steer
every chat filed under them, the chat settings are a rail of named groups rather
than one long scroll, and the transcript takes a font size of your choosing; in
preview, crewmates group into teams with their own notes and work log, and Jev
routes a session's turns. Remote crews chain, so a crew you reach through
another crew becomes a tab of its own, and on a phone the chat page folds into
one bar.

### Watches that wake you only when it matters

- **A wake judge screens a monitoring loop**: say what is worth waking for when
  you arm the loop, or leave it to the shipped default, and a tick that finds
  nothing new costs no model turn while a merged or closed pull request ends the
  watch.
- **A reviewer's words count too**: a pull request watch wakes the agent when a
  review or a comment asks for a change or asks a question, not only when a check
  goes red.
- **Judge verdicts go on the record**: every screening writes a wake judge notice
  into the chat, and the Decisions (Jev) card under Settings → Developer →
  Feature Previews adds an opt-in row that lets Jev read what a loop is watching
  and choose which judge answers.

### The desktop app arrives ready

- **It carries its own agent CLI**: a fresh macOS, Linux or Windows install runs
  the agent after sign-in alone, and the setup screen shows the sign-in command
  for the bundled copy.
- **Reach another machine from the failure dialog**: when no local gateway
  answers at launch, Add Remote Crew opens a four-field form whose Save and Retry
  dials that crew straight away.
- **Focus mode gets out of the way**: the hover-revealed sidebar and top bar
  close once the cursor leaves the window, and only one reveal shows at a time.

### Redaction you can read

- **A removed credential explains itself**: a lock tag in the reply opens a card
  naming what matched, which file or command it came from and how to reach the
  value safely, with a one-time coach on the first removal in a session.
- **A blocked link says why**: the card names the destination and the rule and
  offers Open once, Allow for this host and Inspect, with the hosts you allowed
  listed under Settings → Security → Allowed link hosts.
- **Read a secret file unredacted, on purpose**: Settings → Security gains a
  Credential redaction in file views toggle, on by default, that unmasks files
  the dashboard opens for you while chat, channels and history stay redacted.

### Chat, sized and steered your way

- **Message Font Size scales the whole conversation**: one stepper under
  Settings → Chat → Transcript sizes text, code, diffs, tables, chips and the
  composer in every session, and the Compact column widens to match.
- **The turn minimap becomes a scrub rail**: press and drag along it to scrub the
  chat, hover for a preview of a turn and its neighbours, and move it to the
  right edge with the new Minimap location setting.
- **Small conveniences**: a Cancel upload button while a file uploads, an opt-in
  Double-click to edit your messages toggle, a Search box in the Keyboard
  shortcuts dialog, and Rename on a terminal tab.

### Folders that carry their own steering and order

- **Steer every chat in a folder**: a folder's settings take a list of additional
  steering directories, and every chat filed under it or its subfolders starts
  with that steering on any agent backend.
- **Sort folders your way**: the sidebar's sort menu gains a Folder order choice
  of your own arrangement, by name or by date created, and every folder picker
  follows it.
- **See a conductor and its workers as one tree**: the sidebar's lane button
  offers a conductor view that nests each session under the one that opened it,
  with child and needs-you counts on the collapsed row, and every crew arrives
  collapsed to one row. It reads the crew log, which now records unless you
  switch it off.

### Tags, folders and titles you steer

- **Say which tags an agent may set**: every tag in the sidebar's Manage Tags
  panel carries an Agent permissions choice of Human only, Agent: add only or
  Agent: add and remove, and a tag made before this release reads Set up agent
  permissions until you opt it in. While that permission store cannot be read the
  panel says so and still lets you rename and recolour.
- **Right-click a folder**: a right-click or a long press on a folder row opens
  the same menu its three-dots button shows, at the pointer, with Rename, New
  subfolder, New ephemeral chat, Move folder to, Folder settings, Hide folder,
  Hide when empty and Delete folder.
- **Session titles keep up with a long chat**:
  `dashboard.title_refresh_every_turns` in `config.json` re-examines an
  auto-generated title every N turns instead of only at the eighth and
  twenty-fourth, and renames it when the topic has moved. It is off by default,
  costs one background call per refresh, and never touches a title you wrote
  yourself.

### Settings you can find

- **Chat settings in named groups**: Settings → Chat is a rail of Transcript,
  Composer, Sessions, Side panel, Model, About You, Discovery and Advanced
  instead of one long scroll.
- **Search settings from the sidebar**: the settings search box is pinned at the
  top of the Settings sidebar on desktop and stays put while the tabs scroll.
- **Credits by the day**: the Usage drill-in's Daily History table shows each
  day's credits used and its share of the plan allowance, and the balance is read
  automatically with no setting to flip.

### Agent templates, and crewmates with names (name TBD)

- **An Agent templates tab under Agent Capabilities**: see every installed
  template grouped by origin, create, duplicate, edit or delete your own, start a
  one-off chat with one, or enroll it as a crewmate, while package and built-in
  templates stay read-only with Duplicate to edit. The Schedule page's Agent list
  groups the same two kinds under Crewmates and Agent templates, and a template
  job runs on the default crewmate's workspace and memory without creating
  anything new.
- **A display name for a crewmate**: the Display name field on the crew form
  under Agent Capabilities → Agents labels the crewmate across the dashboard
  while its id keeps driving schedules and the CLI.
- **Twin skills told apart**: when two packages ship a skill under one name, the
  agent editor's skill picker and chips show where each copy lives, and a failed
  skill catalog load says why.

### Sessions that fork, nest and follow you into a DM

- **An agent can fork a transcript**: the new session inherits what the
  dashboard's Fork button gives it, and the agent can adopt or release another
  session so it nests under, or leaves, the caller in the sidebar.
- **Your own Discord or Telegram DM can run a conductor**: it dispatches workers
  and uses the work ledger, where a channel session used to be refused outright.
- **A conductor can rebuild its work ledger**: the crew log's record of every
  write is enough to reconstruct it.

### What an agent may do with your sessions

- **An agent can choose a session's model**: a session an agent opens for you can
  start on a model it names, and an agent can move an idle session of yours to
  another model, which takes hold at that session's next turn. The pick shows in
  that session's model chip like one you made yourself, a choice you make in the
  meantime wins over it, and a session with a turn or sub-agents in flight keeps
  its model until it is stopped.
- **An agent can pin a session**: pinning or unpinning a live session at the top
  of the sidebar follows the same ownership rules as filing or tagging it. Both
  this and the model pick need an agent whose template mounts the dashboard tool
  set, and an agent talking to you from a messaging channel is refused.
- **The crew log records out of the box**: every chat's redacted record is kept
  without setting anything, so session ledgers, the conductor work board and the
  Issue Radar crew ledger work on a fresh install. Deleting or trashing a
  conversation takes its crew log with it, the storage screen counts the log with
  the session, and `KIROCREW_CREW_LOG=0` switches the whole thing off.

### Crewmates grow into teams (Preview, name TBD)

- **Group crewmates into teams**: with the Crew Members preview on under
  Settings → Developer → Feature Previews, the roster's plus menu gains New team,
  and opening a team shows what each crewmate is doing now, the questions waiting
  on you, and the week's activity.
- **A crewmate keeps its own notes, work log and panel**: opening one shows its
  standing notes, the sessions it is driving with its patrol, and the panel it
  publishes for you.
- **Create your first one from the page**: an empty roster shows a New crewmate
  button, and the plus menu offers the same once crewmates exist, opening a dialog
  for its name, what it is built from and what it looks after, with workspace,
  model, triggers and colour under Advanced. Meet CrewMates still walks four steps
  and gives it a standing job with a schedule. Either way its chat opens with a
  greeting already seeded, and returning to the page reopens the crewmate you used
  last.

### Decisions (Jev) grows up (Preview)

- **A wake judge without a Jev key**: the Quiet check-ins row on the Decisions
  (Jev) card under Settings → Developer → Feature Previews lets a monitoring
  loop's judge run on the model provider this machine already uses.
- **Routing without arming each chat**: with the switch on, any session left on
  Auto is routed for each turn and its composer chip reads Auto (Jev).
- **A risky badge you can believe**: a tool call is flagged risky only when the
  provider is at least 80 percent sure, and a decision may carry the last two or
  three turns within the ceiling you agreed to.

### Memory you can switch off

- **Automatic memory writes are optional**: `memory.persistence_enabled` in
  `config.json` stops the gateway distilling your sessions into memory at all.
- **Each injected block is separately switchable**: `memory.inject_memory`,
  `memory.inject_lessons` and `memory.inject_activity` drop the memory, lessons
  and activity blocks from a turn.
- **See what recall cost**: with Developer Mode on, the context breakdown adds a
  Facts recalled for this task row and draws the whole breakdown as a stacked
  area chart over the session.

### Approvals and apps reach further

- **Approve a sub-agent from Discord**: an agent working in a Discord channel,
  thread or DM posts its Approve and Deny buttons there instead of leaving the
  request unanswered.
- **An MCP app can send a message into the chat**: a click or a form submission
  in a server-authored app lands in the conversation labelled Sent by the app,
  never as your own words.
- **Papyrus panels are yours to size**: drag the file tree, PDF preview and
  co-author panel boundaries, and Papyrus remembers the layout and whether the
  co-author panel was open.

### Apps that finish the round trip

- **See what a shared MCP backend will run**: with Developer Mode on, turning a
  server's Stub switch on under Developer → MCP Management opens a review of the
  exact command and environment one shared backend would launch, and nothing
  changes until you approve. A server whose command changes afterwards is marked
  needs approval and keeps running inside each session until you approve the new
  one.
- **A file sent to WeCom arrives as a file**: a PNG or JPEG lands as a picture, an
  MP4 or WebM as a video and anything else as a download, where WeCom used to
  receive only a link back to the dashboard. Pictures are capped at 2 MB and files
  and videos at 20 MB, and a larger picture is still delivered, as a file.
- **Code Review Sage lists the reviews waiting on you**: a Requests tab beside
  Pull requests and Reviews shows the open pull requests across your repositories
  that ask for your review, and ticking one starts a Sage review the same way. It
  needs a signed-in GitHub CLI and refreshes when you open the tab or press
  refresh.

### More backends, and hooks you can author (Preview)

- **DeepSeek Harness joins the selectable backends**: with Developer Mode on,
  pick it on the Developer page's Agent Backend tab after installing `dsh` on the
  gateway host, and hand it its provider key by mapping an environment variable
  to a Settings → Secrets entry in `agent.deepseek_env`.
- **Write a hook for any of the eleven Kiro Agent triggers**: the event picker
  under Agent Capabilities → Hooks adds task, file and manual triggers, each
  marked not fired yet or never fires until something fires them, and Test runs
  any of them now.
- **A welcome message and Powers reach a KAS session**: what the dashboard
  transcript gets, that session gets too.

### The sandbox, on your terms

- **A strict sandbox tier**: set `agent.sandbox` to strict, in `config.json`,
  with `kirocrew config set`, or on the Developer page's Config tab, to hide the
  cloud, ssh, kube and gh credential directories from every agent subprocess.
- **Fewer false refusals**: a command that only mentions a dangerous verb as
  data, and an ordinary command or file read while the host is under load, now go
  through.
- **Images are not tokens**: an ordinary JPEG passes the credential scan on every
  delivery path instead of being refused as a bot token.

### Remote crews, pinned and chained

- **Pin a remote crew to a subnet**: with `instances.enabled` on in
  `config.json`, the launch form under Settings → Remote Crew gains an optional
  Subnet ID field, and a launch that names one lands in that subnet and its VPC.
  Leave it empty to keep automatic discovery, and give the subnet internet egress.
- **A crew behind a crew gets its own tab**: connecting to a remote crew from
  inside another crew's pane adopts it as a top-level tab of this dashboard,
  drawn indented under the crew whose tunnel it rides, and it greys out with that
  parent when the tunnel is down. A chain is two hops at most, the parent must be
  reached over SSH, and removing the parent removes what is chained behind it.
- **Run a Fargate crew unsandboxed, on your own say-so**: a Fargate task cannot
  give the model subprocess a user-namespace sandbox, so the crew container used
  to refuse to start there. Setting the Fargate lane's `internal_only` in
  `cloud.json` declares that the task runs your own crews and that you accept
  what they can read, and the container then starts and warns at startup. Off by
  default and never written by the product.

### Appearance and the composer

- **Choose your font**: Settings → Display gains a Font Family list with a Custom
  option and an Enable ligatures switch.
- **Effort levels come from the live session**: the composer's model chip lists
  the effort levels the running session actually offers, and a Codex pair
  collapses to one row.
- **A welcome screen you can start from**: an empty chat shows a card grid, with
  the memory chip sitting above the composer.

### Glass, tiles and one bar on the phone

- **A frosted composer and coloured Settings tiles**: the composer sits on a pane
  that blurs the transcript behind it, milky in light themes and smoked in dark
  ones, and every Settings section icon sits on a coloured rounded tile. Reduced
  transparency, high contrast and a browser without backdrop blur get a solid pane
  instead.
- **One bar on the phone**: the chat page's title row folds into the top bar,
  leaving the sessions toggle, the session title with its menu, the bell and one
  More actions menu holding pop out, activity panel and split view. The sessions
  drawer gains a rail of the main destinations, a Kiro Account entry opens the
  balance and sign-in card, and a strip under the bar reads Gateway offline while
  the connection is down.
- **Hover the top bar for the machine's vitals**: resting the pointer on the
  System metrics control opens the CPU, memory and disk card with its absolute
  figures, whichever form that control is in, and the card says when the last
  update failed or is more than ninety seconds old.

### Faster to paint, steadier under load

- **Half the JavaScript on first load**: route-only pages load on demand, an
  installed theme is applied from the first frame, and split view stops lagging
  while a reply streams. A non-English dashboard also fetches only the catalog for
  the language you picked instead of bundling all eleven, and Settings → Display →
  Language says so if that catalog cannot be fetched.
- **Session search leaves the gateway process**: indexing now runs outside it and
  its character pass measured 28 to 46 times faster on multi-megabyte
  transcripts, so a search no longer stalls the dashboard.
- **A large sidebar no longer starves your subagents**: the gateway serializes
  its session list once per push and caches the tool-policy read, so the adaptive
  subagent cap stops collapsing to its floor on an idle host.

### From the command line

- **`kirocrew cron add` registers every kind of job**: script, command and
  one-shot jobs take the same options the dashboard offers.
- **`kirocrew doctor` reports skills out of step with the build**: it also counts
  the skill-view alias backlog waiting to be reclaimed.
- **The Browser panel works over a tunnel**: it is served through the dashboard's
  own address, so a remote dashboard reached over SSH needs no second forwarded
  port.

### Notable fixes

**Chat and sessions.** The transcript keeps your place, so coming back to a
session or to a phone tab shows the current state rather than a stale or
far-scrolled one, and a long prompt hands over to its pinned card without a jump
while its copy, pin and edit actions stay reachable. Nothing you type is lost:
text entered while a new chat is opening is kept, a send intercepted by a lapsed
sign-in comes back to the composer, un-toggling a follow-up chip removes only
what it added, a large paste collapses to a chip in split panes and Side Chat
too, and files on a steer or a cancelled queued message keep their chips. A turn
in progress reads Thinking, a background pane that started while you were
disconnected shows as running after reconnect, and a session start that keeps
timing out stops offering Resume and says why. Searching History for a short or
numeric term such as a case number now puts the chat whose title is that term
first instead of burying it under long transcripts that repeat the digit,
finishing a rename in the header returns focus to the title, the effort popover
under the composer's model chip stays on screen beside the right edge, and
switching a session's model in place keeps the effort level you chose. A
tool-call row for one of Kiro Crew's own tools reads as what the call does,
Start sub-agent or Pause schedule, rather than a spaced-out tool name.

**Replies, queues and watches.** Inline code looks like code rather than a link
and says Copied on a click, a code block's editor scrolls in place and says edits
are not saved back, a long diff no longer lags while it streams, and Mermaid
labels are no longer clipped. Run now on a queued card works while a sub-agent is
still running, a failed auto-compact waits for those sub-agents instead of
killing them, and a session with sub-agents still active is not swept away as
idle. A pull request watch no longer reports a cancelled re-run as a live
failure, and a refused revision of a monitoring loop is reported in the chat
instead of leaving the loop silently on its old instruction. A request the gateway
could not apply now writes Monitor was not set up, Monitor was not changed or
Monitor was not stopped into the chat, a loop you stopped stays stopped because a
wake already in flight can no longer arm a replacement,
`monitoring.max_runtime_secs` raises the runtime ceiling for a new or updated
watch to thirty days, and every stop leaves one line in the gateway log naming
the reason, the cycle count and the run time. A link whose destination is refused
now renders as plain text instead of a link that pointed back at the page you
were reading.

**Sidebar, board and settings.** Hiding a folder now takes effect in the board
and conductor lanes as well, each lane says how many folders are hidden and its
Show button opens the filter menu where the hide is undone, and a folder's
collapsed row says how many dormant sessions it holds. Settings → Chat → Default
Model applies without a restart and says when the default agent's own model pin
overrides it, with one click back, while Settings → Display lists installed theme
packs after sign-in and offers Retry when the list cannot load. The dashboard
reconnects on its own after a phone changes networks, streamed text flows every
frame instead of lurching, a plain link inside a widget opens outside the frame,
and the file diff masks credentials on both sides. Closing the session you are in
lands on the row below it, a folder's name stays pinned while its sessions scroll
under it, the first open-session tab no longer hides under the collapsed sidebar's
toggle, and a session whose turn was cut off by an app restart comes back marked
interrupted and offers Resume. Open file tabs no longer slow the whole dashboard,
a query typed into the command bar returns its best match first, dragging a file
in while a menu is open lands the drop, the System page's Sessions tab counts a
shared runtime once instead of once per co-tenant, and the data-handling warning
that opened Settings → Security, sat at the top of the Slack Home Tab and printed
on every command-line start is gone.

**Agents, skills and apps.** An agent spec's hooks and permissions now take
effect on the KAS backend, a sub-agent spawn there reaches the approval card
instead of being denied outright, and an older agent CLI no longer refuses the
generated spec and loses every Kiro Crew tool with it. The Skills queue says why
an approval was refused and flags a candidate that will fail before you click,
and Settings links straight to that queue. Disabling or uninstalling an app
really stops it, scheduled jobs included, the store no longer offers a built-in
this build does not ship, and a server disabled in the shared agent
configuration stays listed as disabled instead of vanishing. One unreadable
lesson no longer stops every chat and scheduled job from starting, the bad row is
skipped and the log names it; reinstalling a skill keeps the copy you had when the
new one fails to write; a crewmate (working name, TBD) can be named with spaces,
periods or letters outside ASCII; a crewmate whose Kiro CLI settings turn off inherited defaults no
longer receives your global steering anyway; and a model pin is judged against the
backend the crewmate actually runs on. An OpenCode session on a machine whose own
configuration carries a per-tool rule starts, a pi release too old for the adapter
is refused up front with the upgrade command instead of a chat that spins, and
goose with no provider configured names `goose configure` rather than showing a
raw protocol error. Updating an installed app on Windows no longer fails while its
backend is running, AsciiDoc joins the formats knowledge ingest reads, and a Word
document's tables are indexed so a fact that lived in a table cell is found.

**Subagents and the agent runtime.** A large wave of background subagents no
longer loses healthy starts to a startup timeout or drains the host's memory, and
a queued spawn's chip says whether it is waiting on memory, a paused cap or the
concurrency limit. A run you stopped is recorded as stopped rather than as a
runtime death, a run cut off by a gateway restart is delivered as cut off rather
than as its answer, and the notice names the resume handle when the conversation
is still on disk. Disabling one Kiro Crew tool no longer breaks every session of
the default agent, a refusal names the unreadable spec or the unreachable
gateway, and a project path with a Windows drive letter is accepted. An agent may
hand off a single task again, because the refusal that demanded a reason for a
one-task delegation is gone. Background sub-agents no longer die a few minutes in
with a provider shutdown message every time another chat takes a turn, an agent
running tests in a container limited to a few cores stops starting one worker per
core of the whole host, and pressing Stop on a goose or pi session while an
approval card is open ends the turn at once.

**Channels and notifications.** An Approve pressed the moment the card appears
now counts on Telegram, Slack, Teams and Discord, a Discord turn that ends with
no text says so instead of hanging on a placeholder, and queued direct messages
from different people are answered as separate turns under the right sender.
Slack no longer splits a streamed word at a flush boundary and reports a file
upload it made as delivered, every other channel now posts the same security
notice Slack did when something was redacted, and a credential can no longer slip
through by straddling two messages. A desktop notification fires once per
approval and only while the window is away, and a conversation that answers
itself is paused after ninety turns in an hour. Choices the agent offers at the
end of a reply reach Slack, Webex, Telegram and WhatsApp even when prose followed
them, and a model's refusal to write a label no longer becomes a conversation name
or a session summary. When two people write while the agent is busy, the second
person's Queued acknowledgement is no longer overwritten by the first person's
answer. A session driven from a Discord DM or a Slack thread can be unlinked from
the session menu and not only paused. In a WhatsApp group you configured, only you
and the numbers on your allowlist can make it reply, anyone else is dropped even
when they mention it, and a person you do admit talks to an agent with no tools at
all.

**Approvals, install and update.** A command that merely mentions chmod, chown or
netcat is no longer refused, and an auto-approve list you wrote yourself in
`mcp.json` or an agent file is now kept, so those tools skip the approval card;
set `mcp.honour_auto_approve` to false to put every verb no server declares back
through the gate, and an app's own list is never honoured either way. An Approve
given from any surface, a channel or a sub-agent included, is checked once more
against the denied-command list and the protected-path rules before it is
honoured, and an approval for a request the transport never recorded is refused
instead of running. The desktop app starts itself
once a still-finishing install completes, offers a retry after you quit another
copy holding the port, and leaves no ghost window behind on macOS. An update that
removes the running interpreter defers or exits cleanly instead of serving a
stale version, the install script recovers from a package manager's
optional-dependency bug on its own, and pods provision on a Windows host with a
stock Python.

**Chats, files and the gateway.** Incognito and temporary chats survive a restart
and reopen from History while still teaching the product nothing, and a chat
holding a pasted screenshot gets its title and summary again. Code and diff cards
keep their controls and their height while highlighting loads, the Files tree
says why a folder is empty, linked or unreadable, and PDFs are searchable again
from the file browser and from knowledge ingest. Member chats made on the
previous release work after upgrading, a custom embedding model no longer aborts
the gateway, and changing the log level reaches the log file without a restart. On
Linux a gateway whose own memory had ever passed a gigabyte lost every PDF it
tried to read, because the extractor's watchdog measured the gateway's peak rather
than its own. A terminal opened from a gateway that was started in the background
now answers Ctrl+C and hangs up on close, the limits on how much run history a
scheduled job keeps apply while the gateway runs instead of only at start, and on
Linux the service commands see a gateway installed as your own user's systemd
unit, naming the scope they act on. A hostname that merely begins with the letters
a token header begins with is left alone in chat, history and channel output, and
on the KAS backend every Kiro Crew tool call had been refused as unattested and
answers again.

**Sessions that start and resume.** A session start on a slow host gets ninety
seconds to come up, a start that keeps failing stops retrying in the background
after three tries and cleans up the MCP servers it launched, and a start that
waited behind another request or got a reply too large to read says so at once.
Resume on a turn cut off by a restart or a crash carries on with that turn
instead of the one before it, a chat whose backend lost its session reconnects
and retries once instead of failing every prompt, and a chat holding an image the
model no longer accepts recovers. Old chats bound to a crewmate the startup
cleanup removed, or to a generated skill view, resume on their agent, the
Crewmates roster drops the generated rows you never chatted with, and a
crewmate's own chat keeps dispatching workers after a restart.

**Kiro Crew's own tools.** Kiro Crew's tools stay available after an update
prunes the previous install, across an in-app restart, and when a shared MCP
backend falls back to running per session, instead of refusing every call as
unattested until the gateway restarts. With kiro-cli 2.27 or later those tools
load on demand under Tool Search, and the desktop app now bundles kiro-cli
2.27.1. An installed agent can be made the default agent and stays the default
while its workspace still declares it, and a project's always-on skill that does
not fit, or a SKILL.md that is not UTF-8, is skipped with a warning instead of
failing every session in that project.

**Subagents and memory under load.** A subagent start is admitted when 2 GB
would remain after it, where it used to want 4.5 GB free, it is priced by
whether it shares its parent's runtime, and on a Mac it also waits while the
kernel reports memory pressure, with the queued chip naming that reason. A
concurrency cap cut under load climbs back once the host sits idle,
`kirocrew spawn run` works from the host's own command line, and a Claude
session running a background command or workflow is not recycled while that
work runs. Chats accept messages a few seconds after a restart instead of about
two minutes later, guide files over a crewmate's budget or behind a symlinked
home are left out or read correctly instead of refusing the turn, and history
consolidation stays bounded however large the memory table grows.

**Config files and Windows.** A `config.json`, `mcp.json`, workspace settings
file or SKILL.md saved with a UTF-8 byte order mark, as Windows editors do by
default, is read like any other file, and an empty `mcp.json` reads as no
servers instead of refusing every session. A `config.json` that does not parse
is never overwritten with defaults by a theme, language or onboarding change,
and the first-run Import setup offers Close setup for now when it cannot save.
On Windows a gateway whose running version an install manager pruned recovers
instead of looping behind the loading screen, an MCP server whose launcher is
strict about the case of its `.exe` name starts, and a slow shutdown of a
process tree is reported as still exiting rather than as a failure.

**Security and scheduled jobs.** Every dashboard route that installs, opens or
enables an app, edits, runs, acknowledges or cancels a scheduled job, reads host
files or drives an agent now requires the dashboard owner, and an app token
manages only its own scheduled jobs. Agent subprocesses can no longer rewrite
`config.json`, `config.local.json` or the kiro-cli MCP registry, Windows
directory junctions get the same checks as symlinks, and the link exfiltration
check no longer flags an ordinary query string. Command crons run on Linux and
macOS hosts whose `/bin/sh` is bash, because brace expansion in the stored
command is refused instead, and the refusal names the cause for each platform.

**Dashboard and desktop.** Open session tabs come back after a restart, the
answer stays visible when a recycle notice follows it, your own queued and
steered messages show as you typed them, and the file and code editors keep the
caret while you type. A dashboard that fails to boot names the script that broke
and refetches it on Clear cache and retry, the desktop app clears its page cache
once after an upgrade, a busy long chat no longer reloads in a loop after a
crash, and Connect your phone opens above the sessions panel. The desktop app
reaches a remote crew whose SSH config runs a helper from Homebrew or
`/usr/local/bin`, and on Linux a gateway started in an SSH session keeps starting
agents, crons and apps after you log out.

## [0.7.2] - 2026-09-28

A small fix.

## [0.7.1] - 2026-09-24

A hot patch for two ways the dashboard had become slow: slow to start a chat, and slow to
move between them.

### Notable fixes

**Sessions and subagents.** The per agent view files Kiro Crew publishes for its agent
backend are now reclaimed as soon as no running session holds one, so that directory no
longer grows without bound. On hosts where it had reached thousands of entries every new
chat and every background subagent paid several seconds before its first reply, and past a
few thousand the backend stopped loading agents at all, so chats failed to start. The
cleanup runs by itself on the next session you open.

**Chat panes.** Switching between chat tabs no longer stalls the dashboard: a pane that
reconnects asks only for the rows it displays instead of the session's entire transcript,
and a message read again reuses the redaction already computed for it.

## [0.7.0] - 2026-09-15

Kiro Crew stops asking you to restart it: almost every setting now reaches the
running gateway the moment you save it, updates check on a schedule and wait for
your work to finish, and queued work survives a gateway restart. Long chats get
a minimap, readable tool-call titles, a model picker that no longer hides
reasoning effort behind a drill in and, in preview, Jev choosing the model for
each turn. Windows gets isolated pods and a gateway that starts about four times
faster, a pull request watch now covers GitLab, Bitbucket and Azure DevOps as
well as GitHub, and a Fargate crew is reachable from your laptop.

### Settings that apply while you work

- **Almost every setting now reaches the running gateway**: saving `config.json`,
  or changing a value in Settings, takes effect at once instead of waiting for a
  restart.
- **A boot-only setting can flag itself in place**: the Slack slash command field
  under Settings → Channels carries a changes need a restart badge that the
  gateway's own config schema drives, and it is the only field that shows one.

### Chat that keeps up with you

- **A turn minimap in the left gutter of a desktop chat** shows one marker per
  turn, with hover previews, click to jump and an end cap that loads older
  history; it does not render on a phone or on a touch pointer.
- **A session's short name opens it**: writing a name like `chat-1380` in a
  dashboard chat now renders a chip that switches to that session when it is
  open, where before only the full slot key did, and a name no open session
  answers to stays plain text.
- **An oversized diff can be expanded line by line**: the simplified view gains a
  Show line-by-line diff control that computes the real patch in the background
  and folds the unchanged ranges away.

### Chat, tuned to your habits

- **The composer's model chip no longer hides reasoning effort behind a drill in
  step**, and Settings → Chat → Selectable Models decides which models the list
  offers, though Auto and a session's active model always stay visible.
- **Choose what Enter does while the agent is working**: Settings → Chat sets
  Steer or Queue as the default, and, while the split send button is showing and
  your send shortcut is set to Enter sends, Cmd or Ctrl plus Enter does the
  opposite for one send.
- **New dashboard chats can start in the memory mode you prefer**, from Settings
  → Chat → Default Memory Mode, and ticket ids or any other plain text can become
  links by pairing a pattern with a URL template under Settings → Chat → Text
  Link Patterns.

### Side Chat, tables and code blocks

- **Side Chat can run read only tools on Kiro CLI**: open it with `/side` or the
  new `/btw` alias and it auto approves read only shell commands and a short list
  of built in read tools under a stripped down agent definition, while everything
  else, including a read only tool served over MCP, is refused because a side
  turn has no approval card.
- **Every markdown table in a reply gets a small action row** to copy it as
  Markdown or as CSV.
- **Long code blocks repeat their copy and edit buttons at the bottom**, so you
  never scroll back up to use them.

### Around the dashboard

- **A bookmarkable All sessions page**: open `/sessions` for a chooser that never
  auto creates or auto selects a session, with search, All and Unread filters,
  status tag chips and Today, Yesterday and Earlier grouping.
- **Back and Forward arrows for the dashboard's own history**: a desktop-width
  window's top bar carries two arrows, with Cmd or Ctrl plus the left and right
  arrow keys as the keyboard twin.
- **Start a chat in a folder without leaving the one you are reading**: Cmd or
  Ctrl click, or middle click, a folder's plus in the sidebar or on the board now
  opens the new chat as a background tab, the same gesture the New button takes.

### Coding hours, and an alert when work finishes

- **Coding hours on Settings → Overview**: a WakaTime card shows the last seven
  days and opens a drill in with per language and per project bars plus Export
  hours as CSV or JSON, once `wakatime.enabled` is on and the API key is stored
  in the secrets vault.
- **Get told when a background chat finishes**: Settings → Notifications →
  Desktop alerts adds a default off Notify when a background chat finishes
  toggle, and flipping it is what asks the operating system for permission.

### Faster and steadier under load

- **The Windows desktop app's gateway starts about four times faster from cold**,
  moving the measured import of its bundled Python from about seventeen seconds
  to about four.
- **Session search returns results sooner on large histories** once a background
  index pass finishes after the gateway starts, and the sidebar repaints a
  bounded window of top rows instead of every row when a new chat lands.
- **Browsing the knowledge library no longer risks freezing the gateway**: a busy
  Knowledge tab on Agent Capabilities, or a contended sync, no longer stalls
  chat, cron and other sessions at the same time.

### Isolated pods, on Windows and from the agent

- **Isolated pods run on Windows**: `kirocrew pod up` and its down, ls, status,
  token, url, logs, prune and provision verbs work through Task Scheduler, for a
  git worktree of a source checkout on a host where your own user may create a
  scheduled task, while `pod api` is the one verb refused there because Windows
  has no unix-domain socket for the pod's private request.
- **An agent can bring a preview pod up by itself**: with the Dev Fleet app
  enabled under Apps → Library, new pod tools let an agent session start a
  worktree's pod and receive its address, port and short lived token, which its
  own sandbox blocked before.

### Windows catches up

- **Turns work again behind a TLS inspecting proxy**, because the gateway no
  longer replaces the Windows trust store for the agent process.
- **A directory junction now trips the same defences a symlink does**, so seeding
  into a junctioned data home is refused by name instead of silently detaching
  it, while a skill install and a source rebuild of the dashboard bundle no
  longer fail over one.
- **Two apps stop refusing Windows work they can now do**: Issue Radar reads
  Azure DevOps without WSL once you enable it under Apps → Library and install an
  authenticated `az` with the azure-devops extension, and PPTX Maker finds a
  LibreOffice for its previews at the default Windows install location even when
  it is not on `PATH`.

### Updates that land

- **Update checks recur instead of running once at boot**: the gateway looks for
  a new version every twelve hours, and an automatic apply pauses new turns and
  defers scheduled runs until the work already in flight finishes.
- **A source checkout update that needs a newer Python than this install's
  virtual environment runs is refused before the checkout moves**, with that
  environment and its interpreter path named.
- **A managed install's update can now be armed from the update and What's new
  dialogs too**: both offer the same host approval step Settings → About already
  had, showing one command to run on the gateway host inside a countdown that
  says when the approval window closes.

### Channels carry more

- **Any file type reaches the agent from a chat channel**: a video, archive, SVG
  or otherwise unrecognized attachment sent through Slack, Discord, Telegram,
  Teams, Webex, WeChat or WeCom is downloaded up to fifty megabytes and handed to
  the agent as a local path with its original name, type and size.
- **A message that arrives while the gateway is restarting gets an answer**: on
  the next start the sender is told in the same conversation that it was never
  processed, with the original text quoted back to resend and nothing replayed as
  a turn, unless it came from an incognito or temporary conversation or a
  WhatsApp group.
- **The agent can edit a Slack message it already sent**: the new
  `update_message` tool updates a message in place instead of deleting and
  reposting, in a tracked channel or the owner's own direct message.

### Voice and dictation

- **Local Piper replies stream as they synthesize** instead of waiting for the
  whole clip, and a blocked playback now says why instead of staying silent.
- **Dictation stops losing text**: dictated words splice into the draft without
  gluing onto what is already there or dropping a selection, an unselectable
  anonymous microphone no longer appears in the Microphone picker under Settings
  → Voice, and an over long recording is refused with a reason instead of being
  silently cut.

### The Browser panel gets hands

- **Annotate mode in the packaged desktop app's built-in Browser panel**, on a
  page open in that app's own embedded browser view, lets you pick page elements
  and attach notes, then sends the numbered list and a screenshot into the chat
  composer for the agent to act on.
- **The address bar now opens a real public website whose address carries no
  query string or fragment**: in an ordinary web browser the page opens in the
  gateway host's own managed browser and is framed back into the panel, so it
  needs that browser installed and only the owner can drive it.

### Watches beyond GitHub

- **A pull request watch now accepts GitHub, GitLab, Bitbucket Cloud or Azure
  DevOps Services URLs**: paste one into the composer's Watch a pull request
  instead form, which needs `glab` for GitLab, `az` with its azure-devops
  extension plus either an `az login` session or a stored `AZURE_DEVOPS_EXT_PAT`
  for Azure DevOps, and `BITBUCKET_EMAIL` with `BITBUCKET_API_TOKEN` for a
  private Bitbucket pull request.
- **Azure DevOps Server and Bitbucket Data Center are not supported**, and an
  Azure DevOps or private Bitbucket watch must be started from a dashboard
  conversation.
- **Stopping a monitoring loop works whichever kind is armed**: asking the agent
  to stop or inspect the loop on your session now reaches a plain timer loop as
  well as a pull request or workflow watch, and answers from a Webex session too,
  where a stop used to be refused or silently do nothing.

### Guided OAuth app setup

- **GitHub and Asana now show setup cards in Agent Capabilities →
  Connections**: Needs configuration leads to Settings → OAuth Apps instead of
  offering a connection that cannot yet work.
- **The owner can configure an OAuth app in Settings → OAuth Apps**: follow the
  provider guide, copy the required redirect URI, and save the client ID and
  write-only client secret without exposing the stored secret in the UI.
- **Configuration is not a verified connection**: after setup, return to the
  provider's normal Connect flow, which still performs its first-connection
  checks rather than treating saved credentials as proof of readiness.

### New seams for app developers

- **An installed app you enable under Apps → Library can add its own tab to the
  chat side panel**, and its own rows to the file overflow menu, workspace tree
  and folder panel.
- **App developers get `ctx.scrub` and `ctx.audit`**: the first redacts
  credentials and exfiltration URLs from outbound data using the same patterns
  the gateway enforces internally, the second writes an app's own
  security-relevant decisions into the same audit log the gateway uses.
- **An MCP server's embedded UI inherits the dashboard's colours, font families,
  radii and shadows**, and re-inherits them when you change theme, for a server
  you route through the gateway stub under Developer → MCP Management with
  Developer Mode on.

### Agents you can shape

- **On the Kiro backend, an agent can inherit its capabilities from a parent
  template**: Agent Capabilities → Agents → the agent's Capabilities pane offers
  Follow the parent template with per row Inherited, Override or Removed choices,
  a review step for incoming template changes, and a preview of what a save will
  write.
- **The model and skills on an agent's template are editable in place, unless
  that agent follows a parent template**: the Agent Template pane shows the
  definition's main fields and your first edit forks a private copy rather than
  changing the shared template, with a Customized marker, a live count of your
  changes and Save as new template.
- **Agents interrupt with a question far less often**: the question card is
  reserved for a permission, an irreversible or costly action and a preference
  nothing can infer, with everything else decided and the choice reported in one
  line.

### Cheaper cron runs, broader knowledge

- **A cron job can ask for minimal context**: creating or editing an agent job on
  the Schedule page offers a Minimal context toggle with an inline hint
  suggesting when it fits, cutting the token cost of jobs that do not need the
  full injected context.
- **Ask the agent to audit your scheduled-job costs**: the new
  `cron-cost-optimize` skill uses recorded run history to recommend a cheaper
  execution mode and never applies a change on its own.
- **Knowledge takes four more languages and reports what it holds**: C#, Kotlin,
  Swift and Scala files are ingested by a folder scan that used to skip them,
  `local_knowledge_search` can be scoped to one namespace, and `kirocrew
  knowledge stats` reports how many sources, documents and items the library
  holds.

### More agent backends (Preview)

- **OpenCode joins Claude Code, Codex and KAS as a selectable backend**: turn on
  Developer Mode under Settings → Developer and install the `opencode` binary on
  the gateway host, then pick the opencode option on the Developer page's Agent
  Backend tab.
- **Kiro Crew's own tools now reach OpenCode and Codex sessions** the same way
  they already reached Claude, except that an OpenCode session withholds one of
  Crew's own servers whole when any of that server's tools is switched off.
- **A policy-blocked tool call on Codex no longer silently ends the chat**, and
  an agent that an installed app registers now starts on KAS, resolved by the
  name it declares rather than by its file name.

### Pi, with its limits up front (Preview)

- **Pi is another choice on the Developer page's Agent Backend tab once Developer
  Mode is on under Settings → Developer**: install both `pi` and `pi-acp` on the
  gateway, with the selector naming missing components and Kiro Crew refusing a
  session whose tool-permission gate cannot be verified.
- **Pi sessions do not carry Kiro Crew's own MCP tools**, which `kirocrew doctor`
  reports, so choose another backend when you need its subagents, scheduling or
  memory tools.

### Jev decides for the turn (Preview)

- **Jev picks the model for a turn**: set a session's model to Auto (Jev) in
  the chat model picker and each turn runs on the model you mapped to a simple,
  medium or complex request through `decisions.model_route` in `config.json`,
  once the Decisions (Jev) card under Settings → Developer → Feature Previews
  is on.
- **Jev decides steer or queue**: choose Auto (Jev) on the send button and a
  message you type mid turn is judged to interrupt the turn or to wait for the
  next one, instead of you guessing about a reply you have not finished reading.
- **The decisions are on the record**: a strip under the reply names the skills
  the turn loaded, what memory recall dropped and what left the machine, takes
  your verdict on whether the pick was right, and a governance profile can turn
  the whole preview off with `capabilities.decisions`.

### Work that survives the host

- **Queued work outlives a restart**: every subagent, task-runner step and
  workflow call is a durable queued row, a gateway restart revives what was
  queued instead of losing it, and concurrency adapts to the host's real
  headroom, with the live picture under Tasks and capacity on the System page's
  Services tab.
- **A per-session record of what happened**: each session keeps an append-only
  log of what it actually did, so long-horizon work survives compaction; a Crew
  log view in the chat right panel folds it into status, usage, timeline, tools
  and approvals when the gateway runs with `KIROCREW_CREW_LOG` on, and a
  read-only `kirocrew-crew-log` MCP server lets an agent verify the trail.
- **Sessions release what they held**: ending a session tears down its whole
  process tree, its subagents and its per-session MCP servers, so a long-running
  host stops accumulating hundreds of megabytes per ended session.

### Notifications you notice

- **A banner beside the bell**: a new notification arrives as a card under the
  top bar, hides itself into the bell for a normal note and waits for you on a
  critical one, several stack into a deck, and a prompt offers to turn on system
  notifications so you are alerted while away.
- **Waiting versus working**: a monitoring loop whose newest reply asks you
  something shows Waiting on you on its sidebar row instead of a pulsing
  progress row.
- **Mute means mute**: muting a channel silences its banners and its unread
  count, and the attention chime sounds only when a conversation hands control
  back to you rather than at every intermediate pause.

### The composer and the Files panel

- **Paths, pastes and spelling**: typing `./` or `../` in the composer opens a
  file picker scoped to that directory, Settings → Chat → Composer gains Show
  Pasted Text in Full (off by default) so a long paste stays editable text, and
  Spell Check Message Input (on by default) turns the browser's red underlines
  off in every composer.
- **Search inside your files**: the chat side panel's Files tab gains a
  Name/Content toggle that searches what is inside your files and opens a hit at
  its line, a right-click on a file offers Download, and the Project menu in the
  tab's header opens a terminal already in the project directory.
- **More attachments render**: the attachment picker accepts a `.drawio`
  diagram, a Word document previews with its real headings and lists, and a
  rendered Mermaid diagram exports as SVG or PNG from its action menu.

### Tool calls and replies that read well

- **Readable tool-call titles**: tool rows in the transcript read as what the
  call does, Read file, Search, Git, instead of a raw shell command or a bare
  tool name, and keep the raw command when a segment cannot be classified.
- **A content-filter fallback**: a refused message is retried once on the model
  chosen next to the throttle fallback under Settings → Chat
  (`agent.refusal_fallback_model`, off by default), and the primary model
  returns on the next turn.
- **Response length reaches every agent**: the Response Verbosity setting under
  Settings → Chat now applies to every agent, built in, custom or scheduled, and
  an agent that declares a welcome message has it shown when it becomes active.

### Folders, sessions and the command bar

- **Folders with icons, found from anywhere**: a chat folder takes an emoji in
  its settings Icon field, typed in or Auto-generated, folders appear in the
  Command Bar (Cmd+K), in Search Everywhere and in the sidebar search, and a
  nested subfolder can be dragged into a new position among its siblings.
- **Artifacts from Cmd+K**: a Search Artifacts row lists the newest artifacts,
  filters by name as you type and opens the one you pick, and a row under From
  your chats on the Artifacts page opens a read-only preview with the save star
  in its header.
- **Sessions travel as files**: the sidebar's Import a session from a file
  action takes an exported session back, a session pushed from a peer machine is
  filed under Imported and then under who sent it, and
  `dashboard.export_include_layer_b` (off by default) lets an export carry the
  exact model context so an import resumes instead of replaying a prefix.

### Crew members, at home and in the cloud

- **Is my crew deployed**: a Cloud button on the Crew Members page opens a panel
  that answers in plain language with one action per state, each crew's drawer
  can show a live webview of what it holds, and the Wake sources block creates
  a schedule already bound to that member's private memory.
- **Fargate crews from your laptop**: Fargate joins SSH and AWS SSM as a
  connection method under Settings → Remote crews, forwarding to the task over
  AWS SSM with no ingress (needs the AWS CLI and the Session Manager plugin),
  and a task lives six hours by default with ten running at most, set by
  `fargate.task_ttl_seconds` and `fargate.max_running_tasks` in `cloud.json`.
- **Ghost reactions**: a ghost crew plays a motion when a turn finishes or
  fails, chosen per crew in the avatar builder's Reactions pane, and a crew
  wearing an appearance pack plays that pack's own sound.

### Apps, from more places

- **Filter the store by source**: the Apps page filters by where an app comes
  from, and a pinned registry shows its label and review tier so you can judge
  how vetted a source is before installing.
- **Bring a plugin in**: `kirocrew app import <dir>` converts a plugin package
  written for another agent harness into an installable app, reporting what does
  not map, without executing anything from the package.
- **Apps that act**: an app can start, steer and stop sessions once you grant it
  that in its trust dialog (off per app), an installed app's rail icon shows
  whether one of its scheduled jobs is running, finished or broken, and Ops
  Mission Control accepts incident.io as a provider.

### Agents, backends and skills

- **Agents as one markdown file**: an agent written as a markdown file with YAML
  frontmatter in `~/.kiro/agents` is listed and usable with no JSON twin, the
  agent picker lists templates alongside crew members without enrolling them as
  members, and an agent can move its session between board tags with the
  `chat_tag` tool under permissions you set in the tag manager.
- **Backends as a list**: Developer → Agent Backend is a list of harnesses with
  a capability card per row saying what it can do and how it treats your MCP
  settings, goose joins as a selectable backend (Developer Mode), and Codex and
  OpenCode sessions now compact.
- **Skills by search, not by word overlap**: `skills.max_triggered` defaults to
  0, so an agent discovers skills from a short index and `skill_search` instead
  of having whole skill bodies injected (set a positive integer to restore the
  old behaviour), Settings → Skills → Discover imports from
  `owner/repo[@ref][:path]` pinned to its commit, and a saved lesson declares
  whether it is a standing rule or a past finding (`applies`: `always` or
  `on_topic`).

### Watches, schedules and subagents

- **Watches that know when to stop**: a structured pull-request watch retires
  once its verdict stops changing, wakes on an edited review comment and on
  named urgent conditions, and several watched pull requests cost one batched
  query per check instead of three calls each.
- **Schedules that fire when asked**: a low-frequency job wakes on its scheduled
  minute instead of being skipped, each job's schedule is shown in its own
  timezone, a persistent job's tab can be filed in a chat folder from the
  Schedule page, and a job whose tool call the security gate refused reports the
  refusal instead of success.
- **Delegation with a reason**: `spawn_run` refuses a single task that names no
  reason and no different model, agent or crew, a subagent is told at spawn which
  of its MCP servers failed or await authorization, and `resource_status`
  reports the concurrency cap actually in force against the configured maximum.

### Security you can operate

- **Approve a flagged file**: the owner can allow delivery of a file the
  credential scanner flagged, armed in Settings → Security and completed with
  `kirocrew file-delivery approve` on the host, and the Denied Commands card
  states what that tier cannot see: the command line, not the body of a script.
- **SSH agent forwarding, by consent**: git commit signing and git over SSH work
  inside the sandbox when the operator writes `ssh_auth_sock_consent.json` from
  outside it, and the private keys never enter the sandbox.
- **Policies fail closed**: a ceiling folded from two policy tiers has its rules
  read, a tool the operator denied is refused when the policy cannot be read,
  and creating or editing a skill over the API requires the owner.

### Windows, Linux and the installer

- **Settings shortcut moves off Ctrl+,**: on Windows and Linux, Open settings is
  Alt+, so a Chinese or Japanese input method can type a comma again, and macOS
  keeps Cmd+,.
- **Installs that say why**: the installer takes prebuilt wheels only and, when
  no release publishes one for the host, stops with a message naming the host
  and the packages (`KIROCREW_ALLOW_SOURCE_BUILDS=1` opts back in), and the
  Linux AppImage starts on distributions without the older FUSE library.
- **A desktop app that recovers**: on a host whose GPU process cannot start the
  app relaunches in software rendering instead of exiting with no window, the
  reconnect splash carries its own Close window control, and name-based command
  auto-approval now works on Windows.

### Faster where it hurt

- **A backlog no longer freezes the rest**: the agent transport yields while
  draining, the status endpoint reads its counts off the event loop, and memory
  ranking falls back to lexical order past five seconds, so one busy session
  cannot hold the dashboard and every other session behind it.
- **Lighter startup**: skill discovery leaves the request path, a fresh session
  no longer injects daily history and old project notes, and a scheduled job
  that reuses its session stops re-sending full session-start context on every
  run.
- **Measured wins**: System page session rows sample in about 150 ms instead of
  about 500 ms, opening a terminal holds the gateway for 0.5 ms instead of
  107 ms, and a dashboard left on a long autonomous session no longer grows its
  memory without bound.

### Notable fixes

For anyone checking whether their particular annoyance is gone.

**Chat and sessions.** Rewinding or regenerating a message no longer discards a
workflow or cron message that arrived at the same moment, and a compaction
summary folds into one expandable Context compacted card instead of a multi
kilobyte reply in the middle of the conversation. You can fork an incognito or
temporary session, and download a persistent one from its session menu with
Export to a file to move it to another machine. A sub-agent wave also stops
claiming completion while a member's own nested work is still running.

**On a phone.** Chat opens and stays at the bottom of the transcript, composer
menus follow the box when the on screen keyboard opens or closes, nested menus
open inline instead of running off screen, and the empty strip above the header
in Android browsers is gone. The dashboard also makes fewer small requests at
startup, which removes one source of mobile loading failures behind proxied
connections, and a failed boot-critical script now shows a visible failure panel
instead of a blank screen.

**Security.** Inbound WeCom media downloads now connect only to the addresses
that were checked, and the dashboard's link preview fetch uses the same pinned
connector. Configuration import vets an archive's declared inventory before
extracting anything, and a configuration export no longer follows a link out of
the crew directory. A local security policy that cannot be read is skipped with
one warning where a central governance document is present, and a signature it
cannot verify reads as unverified rather than ungoverned.

**Approvals and the command gate.** A file edit is now judged by the path it
writes rather than by scanning its text, so an edit that merely quotes a blocked
command goes through while one naming no resolvable target is denied. A narrower
auto-approve grant correctly covers a matching subagent tool call, and an
approval card for a command the gateway could not fully parse keeps its
session-wide Trust option. Channel agents can no longer create or retarget a
scheduled job, so move that scheduling to a dashboard session.

**Tools and files under load.** A failed re-probe of an MCP server keeps its last
known tool list instead of reporting a server that lost every tool, and on an
install that has stubbed a server under Developer → MCP Management, slow replies
no longer make the shared broker's supervisor kill a healthy daemon. Files with
punctuation or emoji in the path open again, and the dashboard's file endpoints
do their filesystem work off the gateway loop, so a wedged mount can no longer
freeze chat, scheduled runs and tunnels.

**Messaging.** Prose that merely mentions the steering marker is no longer cut
off mid sentence on any chat channel, and several more option marker spellings
whose brackets do not pair up render as plain text instead of reply buttons.
Slack no longer shows a false error when a progress card update is merely
rate-limited.

**Lessons and remote crews.** Removing a lesson can name one repository scope, so
a repo scoped lesson and a global one that share the same wording no longer both
vanish. A chat bound to a remote instance also fills its model list instead of
showing an empty one, allowing the remote gateway a longer first read and
re-polling a partial answer rather than caching it.

**Dashboard polish.** Switching between chats honors each conversation's
folded-steps preference from the first paint, without briefly expanding the
transcript and moving your reading position. Reading a session in one open window
clears its unread badge everywhere else, a session link to a closed session
declines gracefully instead of navigating to a dead page, and widgets detected as
hardcoded light canvases stay readable in dark mode wherever they render,
including artifact pages and library thumbnails.

**The terminal, artifacts and shortcuts.** Ctrl+Shift+C copies the selection in
the packaged desktop app, Enter runs the line you typed rather than a completion
you never arrowed onto, and command completion can be switched off under Settings
→ Display. The Add comment popover on artifact pages copies the original selected
text, including surrounding whitespace, with a Copy button or Cmd/Ctrl+C while
the comment draft is empty, and reports a clipboard failure instead of false
success. Settings → Shortcuts records Control separately from Command on macOS,
so custom Control-based Search Everywhere and panel-toggle shortcuts work as
configured.

**Error reports and privacy.** Ask the agent opens a pre-filled error report at
its first line and keeps the taller composer until you start editing. Failed
Browser installs mask npm credentials before displaying or handing errors to
chat, and structured legacy assistant or tool messages render safely with
consistent redaction in both live chat and history.

**Windows links and file reads.** A file read can no longer be redirected by a
junction or symlink planted at the last part of a path, which is how it has
always behaved on macOS and Linux. Rebuilding the dashboard from source replaces
a broken directory link instead of failing partway, and removes obsolete links
without deleting the folders they point to.

**Streaming and rendering.** Scrolling back into a streaming reply holds your
place instead of snapping to the end or sliding the text up from under you, on a
phone as well as a desktop, and find-in-chat paints its matches without
reflowing the message. Math written with LaTeX's own delimiters renders as math,
a diff block opens and closes from the same chip, an options footer with prose
glued after it still renders as clickable choices, and text a model writes after
its own footer is labelled as the model's own. A message whose markdown fails
to render degrades on its own instead of blanking the view.

**Queued prompts and plans.** A prompt typed while a turn is running survives a
gateway restart and returns as a queue card, answering a question the agent
raised mid-turn reaches that turn rather than queuing behind it, and every
composer honours the send-shortcut setting so a stray Enter no longer sends a
half-written prompt from the session grid or side panel. A message sent between
the stages of a running plan is queued for that plan instead of starting a
second turn, and a stage that produced nothing is retried rather than counted
as done.

**Dashboard.** Settings → Channels is now Messaging Channels, so it stops
colliding with the Channels app where several agents share a room, and the
composer's git badge is gone as a stale duplicate of the Git panel, which keeps
the full view. Hovering a row, badge or card changes only its colour so
neighbours stop shifting, a session you close stays gone from the sidebar, a
session opened from a pasted link is renamed from its first real turn instead of
keeping the URL as its name, and a failed artifact-library load says so and
offers Retry. The Git panel no longer draws a clean badge over a working tree it
never read and says the status is unavailable instead.

**Memory stores and members.** Your standing rules reach the model again at
session start, after the startup allowance had collapsed to about a fifth of
its size and on one library delivered 8 of 607 rules. The daily backup covers
the default memory store, deleting a lesson from the Memory tab removes exactly
that row, a named store whose directory was lost is refused instead of being
silently recreated empty, and picking a private member in a brand-new chat binds
the conversation to that member's memory. A member stuck on an old private
store name can be moved to a current store or back to the shared one.

**MCP servers and agent backends.** A session on an extended thinking model no
longer becomes permanently unusable, a server that fails on every attempt stops
being respawned each discovery pass, a value you edit on a server source reaches
the generated spec on the next rebuild, and a server pinned to a path that has
vanished is reported as out of sync with a re-sync offered. Sessions on the
managed KAS backend start instead of timing out, a backend's tool-approval
prompt is delivered rather than read as a cancelled call, and codex, opencode,
goose and pi sessions are no longer refused before the first prompt. Approving
a tool by its `@server/tool` name survives a rename, a disable and a purge.

**Slack, Teams, WeCom and the rest.** Teams answers each queued message under
its own sender instead of merging several people's text into one reply, and an
over-long Teams message is truncated and delivered instead of rejected. A
credential the model split with markup is scrubbed on WeCom, Weixin and Feishu
before the platform reassembles it, internal control tags stop reaching Slack,
Discord, Telegram and Webex readers as literal text, and a reply whose
suspicious link was rewritten now says so. Pressing Stop from a channel stops
the linked dashboard turn, a Slack turn counts as delivered only once the
answer and its choices reach the reader, and a voice memo past the recognizer's
limit is refused with a visible note.

**Crons, watches and subagents.** A cron script whose sandbox is torn down under
it fails loudly instead of reporting a run that persisted nothing, a long run
summary keeps its outcome line and links, and Autopilot recognises a plan
whatever its heading style. A pull-request watch keeps reading on the other
rate-limit budget instead of retiring itself, stops waking you on a cancelled
check a newer run already replaced, and a session whose monitor its owner
stopped is told the arm was refused. Agent process trees whose launcher exited
early are reclaimed, where field evidence found ten such trees holding 4 GB on
one host, and a subagent already running when the page reconnected reappears
in the Subagents panel.

**Windows and macOS.** A killed runtime reports its real exit status instead of
"not reaped", the crash log survives non-ASCII text, MCP servers connect under
a path with a space, a percent sign or mixed-case segments, and files behind a
junction path open. A toolbox-launched or version-swapped Windows gateway is
recognised as its own so sign-in retries, recovery and quit work, the Windows
app offers its own updater and release stream, and a running MCP gateway daemon
is detected so `doctor` stops calling it absent. On macOS a zombie provider
process is reaped, a Homebrew `mise` is found without the shell's PATH, and the
desktop View menu's zoom items work again.

**Apps and the terminal.** An enabled app whose backend exits unexpectedly is
restarted, `kirocrew app enable` and `disable` take effect in the running
gateway, the uninstall dialog shows what else depends on the app, and a slow
reader can no longer stop every app UI from loading. A failed Run in terminal
cleans up the tab it created, and dock tabs whose shells are gone do not come
back on reload.

**Diagnostics and sign-in.** An expired Kiro sign-in is reported as such
instead of as advice to enable a billed fallback that spends credits failing,
company SSO sign-in completes instead of reporting the auth service
unreachable, and a crew that registered without finishing its sign-in offers
its device code on its own row. `kirocrew doctor` finds the AWS CLI where AWS's
installer puts it, names the sandbox that really confines a delegated spawn, and
reports that it cannot verify user namespaces inside a confined shell rather
than claiming the host lacks them. `kirocrew stop` and `restart` work against a
gateway the desktop app spawned.

**Privacy and safety.** A bearer token carried in a `?token=` URL is redacted
everywhere the shared scrubber runs, an exported session bundle no longer
carries the host name or checkout paths, and a spawned agent cannot redirect
its own scratch marker at a protected file. Risky tool call flagging takes its
own consent switch under Decisions, off even for someone who consented before
it existed, because it sends the tool's arguments. An exact command trust grant
shows the whole command, and a sensitive-path check that ran out of budget says
it could not verify the path rather than claiming a match.

## [0.6.0] - 2026-09-05

Kiro Crew stops being one agent on one machine: choose the harness that runs
your sessions, start a chat on another crew you are connected to, and let crew
members dispatch workers of their own. Chat gets quieter, with folded diffs,
resumed sessions that stop re-reading their own context, and refused commands
that tell the agent what it may do instead. Python 3.12 is the new floor.

### Before you upgrade

- **Python 3.12 is now the floor**: a host on 3.10 or 3.11 must move up before
  installing or updating, and every installer provisions 3.12 itself when the
  system package manager has none.
- **The installer now brings its own Python**: `curl -fsSL
  https://download.crew.kiro.dev/cli.sh | sh` provisions a pinned CPython
  rather than using the system one, so pass `--system-python` if you
  deliberately build against yours.
- **The command gate no longer fences credential paths by reading the command
  text**: the sandbox's bind masks are the fence now, so check that
  `agent.sandbox` in `config.json` is not `off` if you were relying on that
  text gate.
- **An unattended auto-run plan now stops after two hours**: raise it with
  `orchestrator.max_plan_duration_seconds` in `config.json`, or set 0 to
  remove the ceiling; a stage-gated plan is never cut.

### Pick the harness that runs your sessions (Preview)

- **Claude Code, Codex and KAS are selectable harnesses**: turn on Developer
  Mode in Settings → Developer (off by default), then pick one under
  Developer → Agent Backend, where each option says whether it is installed,
  missing on this machine, or waiting on a gateway restart.
- **A tool pre-approved in Claude's own settings never reaches Crew's approval
  path**, so its deny rules and audit log do not see that call, and Codex
  refuses to start while the sandbox is off.
- **Monitor loops, project changes, follow-up cards and conversation reset work
  on every backend**, where they previously failed closed outside Kiro CLI.

### Remote crews become one dashboard (Preview)

- **Run a chat on another crew you are connected to**: set `instances.enabled`
  in `config.json` and turn on Settings → Developer → Feature Previews → Chat
  on a crew (both off by default), then pick the peer under New chat on crew in
  the sidebar's new-chat menu; the transcript stays local while every turn runs
  on that crew.
- **A session that runs elsewhere carries a server badge and the crew's name
  in your sidebar**, so remote work is openable from the list you already read.
- **Crews connect themselves** on app load and on tab focus, on by default and
  switchable at Settings → Remote Instances → Auto-connect crews.

### Chat that stays out of the way

- **Diffs start folded** as a chip naming the file and its +N/-M counts, and
  Settings → Chat → Plain diffs (off by default) renders patches as plain
  monospace text instead.
- **A sketch pad and a share action**: the composer's + menu gains a Sketch row
  that draws an image and attaches it, and an assistant reply's Share as image
  action exports a branded PNG or prefills an X or LinkedIn post.
- **The composer says where you are, and gets out of the way**: its footer
  shows the project's branch and uncommitted file count, the context popover's
  threshold slider sets compaction for this session alone, and the + menu's
  Collapse the message input hands the room back to the transcript.

### Sessions you can find, file and leave open

- **Search sessions by the pull request, review or issue on their badge** from
  the sidebar search box, not just by title.
- **A resumed session no longer re-injects its full memory, lessons and skills
  block**, so an idle session that comes back reaches compaction far later.
- **Folders auto-tag the chats you start in them**, set under the folder
  menu's Folder settings, and the sidebar's Collapse dormant sessions picker
  now defaults to 7 days instead of 2.

### Agents that dispatch and watch

- **Agents arm their own watch**: an agent can start, revise and stop a
  monitoring loop on its own session from the dashboard, a Slack thread or a
  Discord DM, and a loop that names one pull request wakes the agent only when
  that pull request moves.
- **Crew members dispatch work into worker sessions** from their own thread on
  the Claude and KAS backends, and each worker inherits its creator's trust
  posture so it no longer stalls on a first tool call.
- **Session control is on by default**; set `agent.session_control` to false
  in `config.json` to withdraw it from every agent at once.

### Work that runs for hours, not minutes

- **A chat turn now runs up to four hours**: `agent.chat_turn_timeout_secs` in
  `config.json` rises from 7200 to 14400 seconds, and a genuinely thinking
  model on macOS is attested instead of probed and cancelled at ninety
  seconds.
- **A sub-agent gets three hours and up to 1000 tool calls**:
  `agent.subagent_timeout_secs` rises from 1800 to 10800 and
  `agent.subagent_max_turns` now reaches 1000, where the ceiling was 200.
- **A monitor loop shows its cycle cap** on the composer's goal chip, reading
  `23/24` as the backstop approaches, re-arms after stopping on an unanswered
  approval, and now actually arms on the KAS backend.

### Crew members get faces (Preview)

- **Give a crew a face that reacts**: build its ghost avatar trait by trait or
  upload a picture at Agent Capabilities → Agents → Avatar → Customize, then
  set per-state eyes, mouth and a sound cue for working, done and failed on
  its Expressions pane.
- **The member drawer shows recent activity, its auto patrol, and the
  schedules and webhooks that can wake it** when you pick a member on the Crew
  Members page, where you can also star a crew and filter the roster to
  Starred, Mine, Built-in or From packages; the desktop-only Crew Companion
  app, enabled from Apps → Library, shows one avatar across all displays.
- **Crew is a preview opt-in**: turn on Developer Mode in Settings →
  Developer, then Settings → Developer → Feature Previews → Crew, to get the
  Crew Members entry and the new-crew-chat entry back.

### Apps get a Launchpad

- **Installed apps show as a Launchpad grid** under Apps → Library, each an
  icon tile with a pin badge for the sidebar, an Open button and a menu for
  Details, Update, Disable and Uninstall, and Create Folders From Project is
  new there: point it at a project and it makes one nested sidebar folder per
  package you tick.
- **An app can own background work, Command Bar rows, an embedded chat and
  chips beside the composer**: its manifest declares `permissions.jobs` for
  server-side runs that continue when you navigate away,
  `contributes.commands` for rows in the Cmd+K Command Bar, and
  `contributes.sessionControls` for up to two live controls next to the agent
  and project chips.
- **Dev mode for a UI folder outside an app's install now needs the terminal**:
  the dashboard and the API refuse it, and only
  `kirocrew app dev <name> --confirm-out-of-install-root` grants it.

### Your cloud drive, inside the app

- **AWS Control opens on an Overview** naming accounts, key health, drive use,
  month-to-date spend, live links and the backup schedule, then navigates by
  Files, Library, Backup and Access, each with its own URL; the app ships off,
  so enable it from Apps → Library first.
- **The Files pane previews and renames in place**: images, video, audio, PDFs
  and text open inline, a pencil renames a file, a search box finds one by name
  across the whole section, and drag to move, drop to upload and delete behind
  an inline confirm all still work.
- **A backup survives leaving the page, and an account can be taken back
  out**: coming back to Backup shows it still going, and an account registered
  by mistake is removed from its row's overflow menu, which drops only the
  local registry entry and its consent grants, never anything in AWS.

### Meetings, Jira and the Changes panel

- **Meeting minutes are editable in place**: press Edit this output on an
  agent's card, then Save, or Discard my edits to get the agent's version back.
- **Meetings prepares the meeting about to start** once you set a calendar
  under Meetings → Settings → Calendar; the background polling is already on.
- **A Jira issue keeps its formatting and shows its Fix Version** in the Issues
  panel once a Jira API token is in your environment, and the Changes panel
  now opens instantly from what it already holds and refreshes behind you.

### Channels and MCP servers

- **Saving an MCP server no longer resets your session** on Kiro CLI 2.10.0 or
  newer, and the chat session menu's MCP servers view reports what this
  session actually mounted.
- **An agent can message a channel by name** with `send_message`, reaching
  Slack, Discord, Telegram, WhatsApp, Webex, Teams, iMessage and Feishu.
- **Search your sessions from Telegram** with `/sessions <words>` in a direct
  message; with no words it lists the ten most recent.

### A gate that explains itself

- **A blocked tool call now explains the way forward**, so the agent stops
  retrying the same blocked shape, and `kirocrew doctor` prints a Credentials
  section that lists your AWS profiles without opening a secret.
- **Deny rules survive re-spelling, and ordinary work stops being refused**:
  quoting, escapes, command substitution and wildcard-spelled program names
  still reach the rule they used to dodge, while a recursive `grep` over a
  worktree, a `cd` followed by a pipe and a heredoc carrying backticks now run
  instead of being blocked.
- **A host that cannot sandbox refuses to run the agent**: armv7l, riscv64,
  ppc64le and s390x Linux, a libc without `prctl`, and Windows with Kiro CLI's
  internal sandbox off all fail closed unless you set `agent.sandbox` to `off`
  or `agent.sandbox_allow_unsandboxed_exec` to true in `config.json`.

### Approvals you can shape

- **A sandboxed command can no longer rewrite your ceiling**: the security
  policy, admission policy, profiles and denied-command list are sealed
  read-only in every sandbox mode, so an app script, a hook or a command cron
  cannot grant itself more than you did.
- **A restart says when it dropped your auto-approve grant**, and Settings →
  Security → Denied Commands tags any deny rule your edition contributed so
  you can switch it off by id.

### The terminal, themes and artifacts

- **The built-in terminal draws all sixteen ANSI colours from your theme**, and
  setting `dashboard.terminal.completion.enabled` to false in `config.json`
  silences its inline completion menus.
- **An installed theme pack can rebrand the whole dashboard shell**, product
  name, logo and favicon included, once you add a pack that declares branding
  at Settings → Display → Install Theme.
- **Saving an artifact warns when its colours are hardcoded**, in the agent's
  tool result and on `kirocrew artifact save`, which now takes `--slug` for an
  exact handle and refuses a taken one instead of renaming it.

### Faster, lighter, and measured

- **Every turn reports its tokens, spend and latency across cron, heartbeat,
  subagents, workflows and every messaging channel**, on Developer → Telemetry
  with Developer Mode on; the latency and fault-rate charts also need
  `telemetry.enabled` set to true (off by default).
- **Semantic memory uses about 1.2 GB less**, the session list is over twice
  as fast on a large store, and credential scanning is 2.6 to 2.9x faster,
  with nothing to turn on.
- **The command gate decides a very long command in milliseconds** instead of
  seconds, and the gateway stays responsive while other sessions read large
  transcripts or synthesize speech.

### Installing and the desktop app

- **Setup catches a Kiro CLI too old for agent sessions**: the startup gate
  shows Kiro CLI update needed with an Update Kiro CLI button that runs the
  update for you.
- **Answer a default that changed under you**: `kirocrew config defaults`
  lists stored values still holding a superseded default, `--adopt` takes the
  new defaults and `--keep` records yours as intentional.
- **The desktop app raises OS notifications for alerts and approvals** with
  nothing to switch on, and an externally managed install now reads its update
  commands only from a marker file this user cannot rewrite.

### Around the dashboard

- **Write your own prompts, and see and set each steering document's inclusion
  mode**, on the Prompts and Steering tabs of the Agent Capabilities page.
- **`.docx` and `.pptx` files show their text inline in the file viewer**,
  in-page tab strips are all one pill control, and the PR and issue chips on
  session cards switch off at Settings → Chat.
- **Automatic knowledge folders are gone**: a folder enters the Library only
  when you add and confirm it, and a folder an older install registered by
  itself is held pending until you do.

### Failures you can see

- **Every page, settings panel and app view names a failure**: a failed read
  or save renders one notice with Retry and an Ask the agent hand-off, instead
  of grey text, a toast that vanishes, or a false empty state.
- **A switch reports what really happened**: changing the agent, reasoning
  effort, project or workspace on a chat now says when it failed, rather than
  reporting success and quietly keeping the old value.
- **A tool the host declined says who declined it**: an approval that timed
  out, an exhausted turn budget or a failed Slack delivery no longer reaches
  the agent as "the user denied this".

### Voice input, publishing and your saved settings

- **Dictation works on a macOS desktop install again**, where every attempt
  used to fail at audio decode, and a source install can fetch a verified
  decoder from Settings → Voice → Download decoder instead of installing
  ffmpeg by hand.
- **An artifact can be published to a public HTTPS URL in your own AWS
  account** from its Publish menu, which needs an AWS profile plus
  `capabilities.publish` and `publish.allowed_destinations`, and is never the
  default destination.
- **Dashboard settings survive an upgrade**: chat preferences, diff and
  file-viewer toggles, artifact view and app nav order are mirrored on the
  host, so a port change or a channel switch no longer resets them.

### Notable fixes

For anyone checking whether their particular annoyance is gone.

**Chat and sessions.** The transcript holds your place through new messages,
reloads and a reply that grows, and each turn renders exactly once. Cancelling
a queued message returns exactly what you typed with your files re-staged. A
backend that cannot compact says so at once instead of hanging for five
minutes.

**Approvals and the sandbox.** Denying one tool call denies that call only, so
the agent can revise and ask again. Sandboxed commands run on hosts that
restrict unprivileged namespaces, and the sandbox reclaims its leftover mount
directories. Ordinary commands that merely mention a credential variable now
run.

**Credentials.** Credentials are redacted before long text is shortened
anywhere, so a key straddling the cut no longer survives. Log output escapes
every control character. A URL carrying genuine sign-in parameters is no longer
refused as a bare secret.

**The gateway.** It restarts itself when a package update prunes the running
install, and survives a workspace on a synced or network volume. An interrupted
first start can no longer leave an empty signing key that fails every signed
action forever. Knowledge ingestion, embedding and session teardown do their
disk work off the gateway loop.

**Sub-agents and jobs.** A run parked on an unanswered spawn approval says so
everywhere it is listed. A task run keeps its worktree, branch and lessons
across a gateway restart. A script job can perform state-mutating tool calls
instead of reporting success while writing nothing.

**MCP and channels.** The built-in tool surface comes back within minutes when
a long-lived helper goes stale. A Slack turn that dies mid-reply keeps the
partial answer you already saw. A rerouted thread keeps the agent you bound to
it.

**Knowledge and skills.** Keyword search finds Chinese, Japanese and Korean
text on its own. The skill editor preserves comments, quoted keys and
indentation it does not own. A negative retention value is clamped instead of
wiping all daily memory.

**Windows, desktop and CLI.** A non-ASCII account name or path no longer breaks
diagnostics, the service install or a network-drive permission check. The
signed macOS app no longer reports itself as damaged on a managed Mac. Kiro Crew
imports on Python 3.13 and 3.14, and setup finishes under a C or POSIX locale.

## [0.5.0] — 2026-08-29

Your AWS account gets a control room and your whole fleet gets one centrally
published security policy. Chat grows up: sessions open as tabs, an idle
sidebar folds itself away, and approvals can be answered in bulk or refused
one call at a time. Dictation now works out of the box with no install, agents
can seed and steer other agents' sessions, and a script-installed Kiro Crew
updates itself atomically instead of asking you to re-run the installer.

### Before you upgrade

- **Dictation providers consolidate into one `local` provider** — The
  `whisper`, `mlx`, `parakeet` and `faster` speech-to-text providers are
  retired; a saved setting falls back to the new in-process `local` provider,
  which downloads its own model on first use and needs no external binary.
  The default model is now `base` (a 148 MB download; a stored `turbo` still
  resolves but pulls 1.6 GB), and live streaming text is on by default for
  new installs. `kirocrew doctor` now reports stored defaults that an earlier
  build materialized, so you can decide which to adopt.
- **Snapshot-to-S3 is retired** — `kirocrew snapshot --to s3://…`,
  `--aws-profile`, and the `s3://` fetch path are gone; cloud backup moves to
  the AWS Control app. Snapshots gain restore-into-live-state (replace or
  merge, with a rollback ledger) in exchange.
- **App execution trust is bound to the code you consented to** — A grant now
  records the repository it covers; an app whose name later resolves to
  different code is refused, and a legacy grant that cannot be tied to a
  repository asks for one-time re-consent. Installed app checkouts are also
  write-protected against agent edits.
- **Some commands that ran silently now ask first** — Looking like a help or
  version probe no longer counts as approval, a command name that resolves to
  something other than the trusted system program falls back to a prompt, and
  durable "always allow" grants no longer cover structured non-shell tools.
- **Kiro CLI is reached through its published relay** — Kiro Crew no longer
  probes kiro-cli's internal bundle layout or mints access tokens itself; the
  two bundle-path environment overrides are gone.
- **A misspelled security-policy `sandbox` key now fails validation** instead
  of silently leaving the sandbox floor ungoverned, and a malformed `publish`
  section now denies publishing rather than quietly dropping its restriction.
- **A release can declare a minimum supported version** — An install below the
  floor gets an update prompt that cannot be snoozed, skipped or dismissed.

- **Knowledge moves into Agent Capabilities** — The standalone Knowledge page
  leaves the sidebar; its content lives in the Knowledge & instructions tab of
  the Agent Capabilities page, and old `/knowledge` links redirect there.
- **The standalone Auto-Triage Pipeline app is retired** — Its boards move
  into Issue Radar as a fourth board that follows the selected repository; the
  separate app, its store listing and its per-app saved repository are gone.
- **Disconnect now really disconnects** — Removing a connection also revokes
  the locally stored OAuth grant, so reconnecting means signing in again. If
  another agent or scope still shares the endpoint — or the survey cannot be
  read — the grant is kept and the dialog says why.
- **Malformed agent specs fail loudly** — Every remaining reader of an agent
  spec goes through the hardened path: an oversized file, a symlink into a
  sensitive location, or a non-object spec is refused with a clear error
  instead of being silently skipped or half-applied.
- **`kirocrew gateway --no-tunnel`** — A gateway started with the new flag
  refuses to publish a tunnel for its whole lifetime, regardless of
  `tunnel.enabled`. Dev Fleet pods pass the flag whenever the target checkout
  understands it — an older checkout keeps its previous behavior — and pods
  are reached with SSH port forwarding either way.

### Your AWS account gets a control room

- **AWS Control** — A new built-in app puts your AWS accounts on one surface:
  an Accounts page with a health light and reconnect guidance per account,
  and a per-account console with Library, Drive, Backup, Bill and Access
  views over a private, versioned, owner-only S3 bucket — consent-gated, with
  audited mutations.
- **A cloud drive you can browse** — The drive is its own page: browse and
  create folders, delete a folder and everything under it, and see the share
  ledger alongside.
- **Restore a snapshot into live state** — Replace or merge a snapshot into
  the running install, per component, with a rollback ledger to undo it.

### One policy for the whole fleet

- **Centrally published security policy** — An administrator can publish one
  `security_policy.json` at a URL and have every host fetch, cache and
  periodically refresh it. A policy change binds fleet-wide with no restart
  and no host visit; an unreachable source serves the cached copy, and a bad
  document is rejected rather than lowering the running ceiling.
- **Enterprise MCP governance** — On an enterprise Kiro account with an
  admin-configured MCP registry, org-level MCP controls (including a version
  pin) now take effect. Personal accounts are unaffected.
- **A tamper-evident audit log under concurrency** — Two Kiro Crew processes
  writing at once no longer break the audit chain's verification.

### Dictation that just works

- **No-install local dictation** — One whisper.cpp model stays resident in
  the gateway: a short utterance transcribes in tens of milliseconds, live
  text appears as you speak, and a session keeps transcribing across pauses.
- **Silence stays silent** — A filter drops the model's silence
  hallucinations and caption boilerplate instead of turning them into notes.
- **Settings apply without leaving the panel** — Speech settings that need a
  gateway restart now offer the restart button inline.

- **Watch words settle** — While you dictate, in-flight words fade in as they
  stabilize and flash when a revision changes them, so you can see the
  transcription firm up; the panel never mounts under reduced-motion.

### Sessions become tabs

- **Session tabs** — Keep several sessions open as tabs above the transcript:
  middle-click or modifier-click a sidebar row to open one, each tab shows
  live status, and the set persists per surface.
- **Dormant sessions fold away** — Sessions idle past a threshold you choose
  collapse behind a "Dormant sessions (N)" expander per folder; pinned,
  running and unread rows always stay visible.
- **Deep-linkable settings** — Settings pages live at real URLs like
  `/settings/display/session-colors`, so any screen can be bookmarked and
  shared.
- **A project folder shows its files** — Project tabs gain a full expandable
  file tree with search and refresh, opening files in de-duplicated tabs with
  find and save chords that act on the tab you can see.
- **Wide notes** — A markdown note can be lifted out of the reading column to
  full width, and the choice is remembered per device.

- **Ephemeral chats from the + New menu** — The create menu gains an
  Ephemeral submenu: Incognito (reads memory, writes none) and Temporary
  (neither) sessions, one tap from the sidebar.
- **Agents can color their sessions** — An agent's `session_color` tints
  every session it starts that has no color of its own, applied at render
  time so editing the agent re-tints them live; a manual pick always wins.

### Approvals you can steer

- **Approve or reject everything at once** — When several tool calls wait on
  you, one click answers all of them, and the confirmation lists every
  command it covers — not just the newest.
- **Reject once** — Refuse a single tool call and still get asked about the
  rest, instead of rejecting the whole batch.
- **Commands you can read** — A long shell call with no stated purpose shows
  a short readable digest of what it does; the verbatim command stays one
  hover away.
- **Approvals in the CLI** — `kirocrew chat` now shows tool permission
  prompts and lets you answer them, so a turn no longer hangs silently until
  it times out.
- **The approval bar teaches the modes** — It now points at the
  approval-mode picker, so Reads, Trust and YOLO are discoverable instead of
  confirming every step forever.

- **Name-grants verify identity on every surface** — An "always allow" for a
  shell command now checks, on every auto-approve path including headless
  runs, that each program name still resolves to the program it named; a
  shadowed or agent-writable resolution falls back to the prompt — or to the
  headless deny — instead of inheriting the grant.
- **Trusted Slack bots** — `slack.trusted_bot_ids` lets named bots through
  the bot filter for multi-gateway meshes, with a per-thread turn limit so
  two trusting gateways cannot answer each other forever.

### Agents that drive other agents

- **Seed and steer peer sessions** — `session_send` delivers a message into
  another session as its next turn, so a coordinator can direct peers instead
  of only opening, reading or stopping them.
- **A conductor for goals too big for one session** — The built-in conductor
  agent decomposes a goal, stands up a session per work item, checks
  acceptance, and decides each next round — patrolling on a monitoring loop
  that survives tab closes and turn caps.
- **A durable workflow library** — Promote a session's workflow into a global
  library, manage revisions and lineage from Agent Capabilities, and invoke
  saved definitions with `/workflow`; task-runner plans share the same
  library.
- **Watches that wake on change** — A babysat pull request wakes its watcher
  on human comments, reviews and verdicts — not just check results — and the
  new interrupt controller turns polling monitors into wake-on-change
  interrupts for any script cron.
- **Auditable fan-outs** — Wave digests name the model that actually served
  each member, the live panel flags a downgraded model while the run is still
  going, and a finished subagent's results survive a gateway restart.

### Update itself, anywhere

- **Atomic self-update** — `kirocrew update` installs the new version into a
  fresh, signature-verified tree and switches to it atomically, so a
  script-installed Kiro Crew updates itself.
- **Windows updates install in place** — "Restart & Update" shows installer
  progress and relaunches the new build instead of nesting a copy and
  reopening the old one; kept Start Menu and Desktop shortcuts are repointed,
  and installs are much faster.
- **An honest About page** — Settings › About shows when the last update
  check ran and when the next is due, reports your real OS and architecture,
  and the post-upgrade "What's new" modal shows the notes for the version you
  are actually running.
- **No more downgrade nags** — Running ahead of your channel's published
  release no longer produces an older-build update offer, and a hotfix
  published on an old release line can never move a channel's update feed
  backward.

### Secrets leave more files

- **`kirocrew secrets import`** — Move plaintext credentials out of `.env`
  into the encrypted vault, leaving a `secret://` reference behind; dry-run
  by default, `--apply` to commit.
- **Redaction happens before truncation** — Credentials near a truncation
  boundary are redacted before the text is cut, so partial secrets stop
  leaking into audit rows, logs and dashboard payloads; hook output is
  redacted too.
- **Owner-only from the first byte** — Windows `config.json` writes are
  locked to your account (over a thousand times faster than before), and
  secrets written during pod setup and snapshot restore are locked down
  before publication.

### Phones and touch

- **One-click phone access** — A single "Set up & show QR" action enables
  trust, restarts the gateway, publishes over Tailscale, and hands you a
  sign-in QR code — and a phone session now survives gateway restarts and
  updates instead of needing a fresh scan.
- **A sign-in link for a phone that lost its session** — A signed-in device
  can mint a one-time link; the CLI recovery path remains when nothing else
  is signed in.
- **Video in the composer** — Attach videos up to 512 MB, streamed straight
  to disk and offered by the phone photo picker alongside images.
- **Touch that behaves** — The sessions drawer tracks your finger and can be
  abandoned mid-swipe, pinch zooms the image and diagram viewers instead of
  the whole dashboard, the terminal gains a Paste soft key, and pasted text
  with trailing blank lines stops vanishing on iOS Safari.

- **Copy from a touch terminal** — The terminal gains Select and Copy soft
  keys, so a device with no mouse can select terminal output and copy it —
  the clipboard write stays inside the tap, and an empty selection coaches
  instead of copying the screen.
- **Rotation recovers** — The dashboard re-reads the mobile breakpoint when
  the device rotates, and renaming a session on a phone no longer hides the
  input caret behind the status strip.

### Apps, members, and the store

- **Discover and Library split** — The App Store becomes two pages with their
  own URLs, plus an Updates tab listing every installed app with a pending
  update and an Update All button.
- **Real artwork everywhere** — Every built-in app has a product screenshot,
  light and dark artwork, and use-case guidance on its detail page, in all 12
  languages.
- **Crew Members** — A roster page gives every member a durable pinned DM
  thread, sorted by recent activity, with previews and name search.
- **Apps schedule in your timezone** — An app can set a cron job's timezone
  and skipped dates in code or `app.json`, so "06:00 for this user" fires at
  the right local hour.
- **App backends that fail loudly and heal** — A backend that dies after
  startup is reported as down, stops receiving requests, and recovers on its
  own after a brief wedge; a multi-module backend can import its own sibling
  modules.

- **App art works offline** — Detail hero images, screenshots and icons fall
  back to the locally installed bytes when the registry CDN is unreachable,
  and the detail page shows the version actually installed on this machine
  rather than an older registry number.
- **See who's unread** — The crew members roster marks members with unread
  messages with a dot, orders itself by the latest message rather than file
  mtime, and the badge drains when you actually read the thread.

### MCP servers stop degrading silently

- **A failure count you can see** — A server that keeps failing its health
  probe shows a running consecutive-failure count with one-click reset, so a
  blip is distinguishable from a server broken for days.
- **OAuth sign-in from the servers tab** — Sign in to a remote OAuth MCP
  server directly from MCP Servers instead of being routed through a chat
  session.
- **Misbehaving servers get isolated, not shared** — A server caught behaving
  per-client is given a private backend per connection until it is fixed, a
  broker restart reconnects sessions instead of stranding them, and a stale
  gateway daemon from an older configuration is replaced automatically.

### Meetings translate themselves

- **Line-by-line transcript translation** — Pick a target language and the
  meeting transcript translates as it arrives, on a bounded queue that never
  blocks the transcript itself; a line whose translation fails keeps its
  original text, and nothing leaves your configured model session.
- **No more racing the room** — Opening a meeting now holds until its agents
  finish initializing, and lines spoken during initialization are delivered
  to exactly the agents that were listening when they were said.

### Issue Radar and Dev Fleet level up

- **Triage becomes a board** — The auto-triage pipeline is now Issue Radar's
  fourth board, following the repository you have selected instead of keeping
  its own — so titles, sessions and quotas can no longer cross repositories.
- **Pods wear gauges** — Every Dev Fleet pod shows its memory against the
  cgroup ceiling, CPU, task count and disk, so a heavy pod is visible before
  it becomes a problem.
- **Reclaim closed-PR worktrees** — Manual cleanup gains a closed-PR group
  (each worktree 0.7–2.2 GB) with dirty-tree refusal and unmerged-commit
  warnings; automatic reclamation still touches only merged ones.
- **A pinnable preview port** — `dashboard.browser_view_port` fixes the
  browser live-preview server to one port, so an SSH-forwarded remote
  gateway can expose it.

### Faster and lighter

- **Chat stays smooth under load** — The sidebar no longer re-renders on
  every streaming token, subagent output paints once per frame, and the
  sidebar skips off-screen work above a few hundred sessions.
- **Transcripts load a page at a time** — Opening a session loads one page of
  history with older messages fetched as you scroll, instead of the whole
  transcript up front.
- **Big inputs stopped hurting** — Large-PDF knowledge ingestion and local
  embedding generation use far less memory, the storage screen streams its
  trash summary, and log writes no longer stall the gateway on a slow disk.
- **Windows sizes itself honestly** — The concurrent sub-agent limit is
  derived from real free memory instead of being pinned at three.

- **Long answers render smoothly** — Thinking output batches per animation
  frame and long transcripts share turn-group structure between renders, so
  a streaming reply no longer staccatos the page.
- **A 200-session sidebar stays quick** — Session rows memoize individually
  and subscribe per slot, so a background event repaints one row, not the
  whole list.

### Notable fixes

For anyone checking whether their particular annoyance is gone.

**Chat and the transcript.** A turn's reasoning collapses into a single
"Thought process" row that shimmers while it thinks, instead of stacking
duplicate rows. Stopping a turn during startup actually cancels it. Follow-up
option pills return after a failed turn, appear in split-view panes, and each
chip now carries a complete instruction on its own. Links whose URL contains
raw spaces render as working links. Images hold a fixed placeholder while
loading. Gateway notices render as proper cards. A message you just sent can
be pinned immediately, and un-pinning right after pinning sticks.

**Sessions, history, and search.** Polling a long session for new messages
survives trimming with exact cursors instead of a permanent error. A `?sid=`
deep link opens the session you linked. Switching to a dead session snaps you
back instead of stranding the dashboard, and a server error during the switch
no longer replaces a live session. A chat created in a project-scoped folder
starts in that folder's project every time. Auto-generated titles name the
topic instead of reacting to a cut-off sentence.

**Voice.** Cancelling a transcription or spoken reply reliably stops the
audio process and removes its temp files — across macOS helpers, streaming
dictation, hardware-keyboard touch devices, and voice replies — instead of
leaking processes and files.

**Approvals and security.** The Approve buttons stay visible while a tool
group is expanded. A batch file read nesting a credential path inside an
array argument is caught by the sensitive-path gate. The sandbox refuses to
run when a credential-hiding mount fails. A crafted deny-list regex can no
longer freeze the security gate, and adding a pattern that copies a built-in
names the unsafe fragment. Trust-all sessions stop re-prompting once per
remote MCP call during a fan-out.

**Subagents and automation.** A finished subagent's undelivered results stay
recoverable across a gateway shutdown. A stalled run keeps showing how long
it has been idle after a reconnect. When a turn ends with the model writing a
tool call as text instead of running it, you get a visible notice instead of
a silently stalled monitor loop. When every model in a fallback chain fails,
the error reports the whole walk. Script crons can call MCP tools on
enterprise profiles.

**Windows and the desktop app.** Signing in to kiro-cli sticks on hosts that
keep their identity store under Roaming AppData, and the credit pill reads
tokens there too. The gateway starts under non-UTF-8 Python encodings and
legacy console locales. The app stops yanking itself in front of your work on
reconnect, waits through a slow first gateway start, and detects a Kiro CLI
installed while it was running. The Changes panel works on Windows. MD
Notebook retries a save when another program holds the file.

**Channels.** Streamed Slack replies keep working in Slack Connect shared
channels. Webex accepts binary connection frames. Telegram gets native file
delivery and keeps every restored reference when several images fail.
Discord delivers real files with real names. Feishu is configurable from
Settings like every other channel, and Settings shows the exact install
command when a channel's client library is missing.

**Localization and accessibility.** Counted labels, confirmation dialogs and
sign-in guidance are fully translated in all 12 languages, destructive
prompts quote the resource in your language's own quote marks, and five more
menus gain arrow-key navigation, focus return and screen-reader announcements.

**Since the last insider build.** Dialogs now contain keyboard shortcuts, so
a chord typed into a half-filled form no longer navigates away and destroys
the draft — Escape still dismisses, and an Escape the IME owns never does;
Outlook and Exchange calendar invites with Windows time-zone names land at
the right hour; the image and diagram lightboxes share one set of zoom
controls and shortcuts; a permanently deleted session can no longer be
resurrected by a save that was waiting on a lock; artifact stores opened
twice on one directory share a lock instead of corrupting each other's
writes; WhatsApp outbound messages encode again; and macOS gains a New
Window command.

**Costs and language.** Claude-backed sessions carry cost and cache-token
fields through background consumers and drop a non-USD cost rather than
mislabeling it; product names come from the i18n catalog in every language;
the Simplified Chinese UI consistently says 产物 for artifacts; and unchecking
a follow-up option removes only its generated suffix, never your edits.

### Contributors

@adiarora06 @anant-kaushik @andreyaurelien @aniruddhaadak80 @billsbdb3 @billygerhard
@bolichen97 @buluoray @c020627 @chenmingwei23 @cixuuz @CrysisDeu @DeryFerd
@dwu96 @flukschander @GoZippy @helenastafford @iamwhatever @isotope14
@jeeshofone @jingchaodev @kaizawa97 @kyleseaman @leonlaiyc @leozhad
@LucaButBoring @mbriones98 @md-abusayeed @mrbeag @NicholasRBowers @Pearcekieser @pepmach
@peterhieuvu @piyushrajyadav @pkot98121 @psantus @ptias @rnoack1 @robomnis @RohanK6
@royosherove @rubencu @SebastianYuSun @ShotaroKataoka @shrihan-vijay @Tiger-0512
@unstablebrainiac @warren830 @welikoiwanenko @xuejinT

## [0.4.1] — 2026-08-28

A display fix for stable-channel installs: the About page no longer shows the
running build or an available update under its internal release-candidate stamp.

### Notable fixes

- **Available updates show their release version** — On the stable channel, the About panel's "a new version is available" line now shows the clean release number (0.4.0) instead of the internal candidate stamp it was built from (0.4.0rc14). The update mechanism itself is unchanged and keeps using the exact published version.
- **The version chip shows the release you installed** — The About page's version badge and the Settings footer now show the clean release number on the stable channel too, instead of the candidate stamp baked into the published build.
- **The update popup names the release, not the candidate stamp** — The "a new version is available" popup now announces the clean release number on the stable channel. Skipping or snoozing a version keeps working exactly as before.

### Contributors

@bolichen97

## [0.4.0] — 2026-08-25

Windows and Linux stop being second-class: both get signed, self-updating native
installers, and Windows gains desktop automation and a real resource ceiling.
Every messaging channel catches up to Slack, three new ones arrive, and secrets
finally live in an encrypted vault instead of your config file. The dashboard
turns into a place to edit code, not just discuss it.

### Windows and Linux become first-class installs

- **Signed Windows installer** — Windows ships a signed installer with in-app auto-updates, published on the stable channel alongside macOS and Linux.
- **Linux deb and rpm packages** — The desktop app installs from `.deb` or `.rpm` with a fixed install path, a desktop entry, and per-format in-app updates. The Linux desktop app needs glibc 2.34 or newer; on an older host use the one-line CLI install.
- **Computer use on Windows** — Kiro Crew can read and drive native Windows applications through UI Automation, so desktop work is no longer macOS-only.
- **A resource ceiling for Windows agents** — The Windows agent tree now runs under a Job-object process and memory limit, mirroring the Linux cgroup control that previously had no Windows equivalent.
- **Provider CLI trust on Windows** — Issue Radar and Code Review Sage now work on Windows, because `gh` and `glab` trust is established by reading ACLs.
- **Managed Python for old distros** — The installer can provision a pinned interpreter into a user directory with `--managed-python`, which works on hosts whose system Python is too old, and stays on that interpreter across updates.
- **Bring your existing setup** — First-run setup imports from Gemini CLI and Antigravity, including their MCP servers and workspaces.
- **Switch Kiro accounts from the CLI** — `kirocrew cloud logout` ends the current sign-in so you can log back in as someone else.

### Every messaging channel catches up, and three new ones arrive

- **WhatsApp** — A new channel links a personal account by QR code, with tool approvals answered by typing a number.
- **iMessage** — A new channel routes through your own Messages.app via a local bridge on macOS, deny-by-default with an explicit handle allowlist.
- **Feishu** — A native Feishu (Lark / 飞书) channel joins the roster.
- **Teams, Telegram, and Webex reach parity with Slack** — Each gains the same commands and capabilities, and Webex adds group spaces, file uploads, and Adaptive Cards. Shared fixes along the way mean `/yolo` and per-session Trust now actually take effect on Teams, Webex, WeCom, WeChat, and iMessage, where they were silently inert.
- **Discord gets a command menu** — Nine slash commands, a model picker, runtime stats, ephemeral replies, and cron delivery, with rate limiting so bursts stop dropping. Images an agent produces upload as real attachments instead of appearing as a filesystem path.
- **Tables survive the trip** — Markdown tables in a reply are re-rendered to fit each channel's formatting instead of arriving broken.

### Secrets leave your config file

- **An encrypted vault** — Secrets are stored encrypted and can be withheld from agents on a denylist, managed from a new Settings → Secrets page where values stay masked and are never sent to the browser.
- **Reference secrets from MCP servers** — An MCP server's environment can name a secret as `secret://NAME`, resolved from the vault at spawn time so the value never sits in on-disk config.
- **Share pooled servers safely** — An operator can declare which environment keys carry per-session identity, which lets MCP servers that use per-session credentials be pooled instead of relaunched.
- **Read what is blocked** — `kirocrew policy show` prints the built-in denied-command rules grouped by category, so the agent can read the list instead of discovering it by refusal.

### The dashboard becomes a place to edit code

- **Real diffs and inline editing** — Side-by-side diff rendering, per-file editing inside the transcript, and a project file tree in the side panel.
- **Tool edits are visible by default** — A file edit made by a tool renders as an always-visible diff card instead of hiding inside collapsed tool details.
- **Many more file types preview inline** — Video and audio play in place, XLSX spreadsheets render with sheet tabs, and notebook previews show embedded images, highlighted code, and Mermaid diagrams.
- **Find and attach files faster** — Folder tabs gain recursive search, right-clicking any file or folder adds it to chat as an @-mention, and you can drop files anywhere on the chat pane.
- **A command bar** — A launcher opens by keystroke and names each row's kind, replacing a full-corpus scan on every keypress. It ships on by default.
- **Live reasoning** — The model's reasoning streams on the collapsed thinking row instead of showing a static label.
- **A terminal dock for the whole app** — The terminal is an app-wide dock tab rather than living inside one chat, and its font comes from a searchable, previewed picker that detects your local fonts.
- **The footer names who chose the model** — Left on auto, the turn footer says which model auto actually picked.
- **Choose which browser the agent drives** — A Settings toggle picks the built-in panel, falling back to playwright-cli (desktop app only).

### Sessions you can find, organize, and hand off

- **Search every instance at once** — Session search spans all connected gateways and interleaves local and remote results.
- **Search by PR or issue number** — A query like `4411`, `/pull/4411`, or `owner/repo#4411` all find the same session.
- **Scroll back through history** — Reaching the top of a long transcript loads older turns instead of stopping.
- **Organize how you like** — Filter by tag, assign any custom hex colour, pin crews as chips, and jump past the ninth session with keyboard letters shown on each row.
- **Apps can file their own work** — An app can create, rename, and reparent chat folders it owns; deleting a folder stays yours alone.
- **Reload without losing the thread** — A Reload action relaunches the agent process in place so newly added MCP servers and config take effect while the conversation survives.
- **Hand work between sessions** — An opt-in dashboard MCP set lets one session message, stop, and read another to pass work along with its context, deny-by-default and gateway-key authorized.
- **Drop a note without spending a turn** — A note appears in the transcript and reaches the agent on your next message, costing no model call.
- **See every linked item** — The sidebar's "+N" source-link chip expands to list every linked pull request and issue.
- **The summary panel stays bounded** — It caps its height and raises its storage rails, so a long summary no longer takes over the panel.
- **Subagents share one ceiling** — Concurrent subagents count against a single memory and process ceiling, so many small spawns cannot exhaust the host between them.
- **Task Runner shows its trust state** — The compose panel gains an auto-approve checkbox and a badge naming the trust state before you run.

### Apps you can install, pin, and build on

- **Install from the official catalog at a pinned commit** — A catalog app installs directly at its pinned revision, so an app can reach you without waiting for a release.
- **Pin your organization's own registry** — A deployment can pin its own app registry and mark it owner-trusted, so its apps clone with credentials from a private forge.
- **Design Tweak** — Point at a local web project, right-click an element in the preview, describe the change, and it lands in a per-project chat session.
- **A Kanban task board** — A one-sentence intent becomes a runnable card that executes in a linked dashboard chat session, and columns can derive from live session state so cards move as the agent's state changes.
- **Auto-Triage Pipeline** — A built-in app showing every crew work item's phase and how long it has been stuck.
- **Issue Radar grows** — Azure DevOps repositories and work items join GitHub and GitLab, with dependency edges, an unblocked-dependency signal, and a Focus Tree graph. Investigations now lead with a plain explanation of the issue before the verdict, written in your dashboard language.
- **External registries appear when the catalog is online** — The store lists apps from registries beyond the bundled catalog.
- **Each app has its own icon** — Channels, Dev Fleet, and Workflows drop the generic placeholder.
- **Crew Mode is labelled experimental** — The create menu says so rather than presenting it as settled.

### MCP servers stop guessing

- **Measure shareability on purpose** — A Measure action assesses whether a server can safely share a process, comparing tool sets rather than only capabilities, and remembers the verdict. MCP Management adds a read-only view of each server's evidence tier and current run mode.
- **The Online badge means the tools are usable** — It says when it was last checked instead of presenting a stale reading as current.
- **Apply & Restart actually mounts a newly installed server** — and says so honestly when it could not, rather than skipping the change or reporting success.
- **Colliding tool names stay reachable** — Registry aliases keep tools from two servers that ship the same name, such as Linear and Vercel and GitHub, both usable.

### Memory, knowledge, and skills

- **Scope a lesson to one repository** — A lesson no longer has to apply to every session, and the scope option that previously did nothing now works.
- **Tune how memories age** — Episodic memory decay is configurable per tag, so different kinds of memory fade at different speeds.
- **Search one knowledge source** — Knowledge search takes a source filter with source discovery, and the graph view gains a source dropdown, physics layout, community clustering, and adjustable depth.
- **Project-local skills** — Kiro Crew can load a project's own skills, gated behind per-directory consent.
- **Hooks explain themselves** — Hooks gain regex and contains matcher modes plus declarative skill injection, and the UI shows why a hook last failed as a badge tooltip.
- **A guided five-whys mode** — A built-in skill walks a dive-deep investigation one question at a time and folds the log into a report.

### Voice, themes, and accessibility

- **Faster local speech-to-text** — A Parakeet provider runs locally on Apple Silicon, faster than Whisper.
- **Stop the read-back** — Escape stops the assistant speaking.
- **OpenDyslexic** — Available as a built-in font family, with a matching monospace face for code and diffs.

### Faster and lighter

- **Boot uses ~875MB less memory** — The embedding model is no longer loaded at startup when there is no embedding work to do; it loads on first real use.
- **The bytecode cache stops growing without bound** — It had been reaching tens of gigabytes; foreign Python processes no longer mirror their standard library under the Crew home, and the gateway prunes its own cache.
- **The dashboard opens immediately** — Boot prints the URL and opens the browser without waiting on MCP probing, and probes each server once instead of twice.
- **Sandboxed spawns are ~1.45s faster each** — A needless credential and hardlink scan on every sandboxed spawn is gone.
- **Graphs and grids load instantly** — The Issue Radar dependency graph serves from cache and refreshes in the background instead of blocking its tab for about eleven seconds, and the multi-session grid loads a bounded slice of each pane instead of full history.
- **Long chats stop leaking** — An abandoned streamed turn no longer holds its entire token stream for the life of the process.
- **CLI commands start more than twice as fast** — `kirocrew` startup drops from 1.3s and 112 MB of imports to 0.5s and 54 MB.

### Notable fixes

**Reliability of the gateway itself.** A slow filesystem used to take the whole gateway down: the sidebar's pull-request status refresh resolved `gh` and `glab` on the event loop, and once those syscalls turned slow the loop stopped serving everything, heartbeat included, until the watchdog killed the process — one host took three such kills in fourteen hours, each ending every live chat session. That walk is now offloaded, as are vector-store initialization, per-agent tool filtering, audit-log reads, session teardown, and knowledge folder-watcher flushes, so a slow disk costs one widget its latency instead of the process.

**Chat and the transcript.** Transcript cards line up with the rows around them instead of sitting inset and narrower in one pane and flush to the edge in another. Lists keep their contents while refreshing rather than flashing empty on every live update. Composing in a non-Latin input method no longer submits mid-composition across the surfaces where Enter, Tab, and Escape are handled, and the folder-suggestion prompt names the folder it is asking about.

**Sessions, history, and search.** Reopening an unchanged history costs a stat instead of a full re-read, saving history updates the index in place, and an auto-compaction that frees no headroom stops immediately re-triggering and burning summaries. A session dropped onto its own pane keeps its own copy, and the header rename editor stays pinned to the session it opened on.

**Cron and tasks.** A job's timeout is charged to its execution rather than to time spent waiting in a queue, so a busy pool no longer kills jobs before they start and one-shots that never dispatched are not deleted. Deleting a single job is recorded in the audit log from the dashboard, MCP, and CLI alike, and the Schedule page shows which session owns a job so you can tell why its results are not arriving in chat.

**Subagents and long-running loops.** Monitoring loops stop when they detect no progress instead of running to their cycle cap, and durable working state on disk keeps per-cycle cost from growing and survives compaction. Each spawned agent gets its own scratch directory, and completion cards name the model a run actually used so a downgrade from a requested pin is visible.

**Approvals, security, and the sandbox.** Several approval-gate and validator bypasses are closed, including a forged flag that could create a git ref and a credential-directory read that auto-approved itself. Two long commands sharing a prefix no longer collapse into one trust label, and the full command is available on hover. Snapshot and restore are hardened against symlink and hardlink attacks, and a partial restore no longer reports success.

**Windows and the desktop app.** Settings survive the package rename instead of silently resetting, a failed app clone actually removes its partial checkout, and starting a task no longer briefly freezes while the memory store initializes. Signing runs once per artifact rather than twice, shortening builds.

**Updates and install.** `kirocrew update` refuses to discard local commits on a diverged checkout and tells you how to override it. `kirocrew doctor` gained a stored-defaults view, detection of agent specs pointing at removed virtualenvs or relocated tools with repair for managed ones, and a warning when an editable-install checkout is stale or on the wrong branch.

**Localization.** Product names stay in English across every locale and are interpolated through a shared placeholder, so the application name renders consistently, and a CI gate now flags catalog entries left untranslated.

## [0.3.0] — 2026-08-17

The agent gained its own browser and can now run several threads of your work at
once. Sessions explain themselves when you come back to them, the dashboard grew
a Git panel and a docking side panel, Linux ARM64 and Windows join the
first-class builds, and you can talk to it by holding a key.

### Before you upgrade

- **Node.js 22 is now the minimum** (24 LTS recommended). A Node 20 install is
  refused rather than failing partway through a frontend build.
- **Multi-account Telegram is withdrawn.** Only a single bot token is accepted;
  move the token you want served to `telegram.bot_token`. Existing config is
  still parsed and preserved, but nothing reads the account map.
- **`kirocrew logout` now revokes refresh tokens**, not just access tokens, so
  logging out actually ends the session everywhere.
- **The terminal no longer scans its output for credentials.** That scan was
  corrupting CJK text and emoji in the PTY stream, and it swallowed secrets you
  printed deliberately. Terminal output is now passed through untouched.
- **Knowledge auto-ingest is opt-in.** A fresh install ingests nothing, and
  spends nothing on extraction, until you switch it on.

### Run several threads at once

- **Crew Mode** — Send the next message without waiting for the last one. Topics
  are dispatched to parallel sub-sessions and answers arrive independently, so
  one chat advances several pieces of work at the same time.
- **Session summaries** — A side-panel tab says what each thread of a session was
  trying to do and where it landed, with anything still open hoisted to the top.
  Old sessions can be summarised on demand. Opt-in, with its token cost stated.
- **Sessions resume instantly** — An earlier chat loads in the background while
  you read it, so the first message sends immediately instead of waiting on a
  cold start, and switching back restores your reading position.
- **You can watch the context fill up** — The composer reports consumption as a
  percentage and a token count, and the turn-stats footer names the model that
  actually served the turn, which matters when you are running on Auto.
- **A wedged turn recovers itself** — A stuck tool, a dead process, or a frozen
  model call is detected and nudged back to life instead of hanging silently.
- **Pinned messages, and a session that admits it needs you** — Pin messages for
  reference; a session waiting on your answer says so instead of looking idle,
  and one running a monitoring loop stays under "In progress" between cycles.

### The agent gets its own browser

- **The Browser panel is the browser** — The agent drives the dashboard's own
  side panel directly: navigate, click, type, screenshot. Browsing happens where
  you are already looking, with no second window and no security prompt. The
  Playwright CLI remains for remote sessions and for a browser you are already
  logged into.
- **Nothing to install first** — Browsing no longer needs Node or npm on the
  machine. A private, verified copy is fetched for you, so a locked-down laptop
  is one click from a working browser rather than a dead end.
- **Computer Use is offered only where it works** — Native desktop automation
  appears on macOS, instead of everywhere and then failing.

### New surfaces in the dashboard

- **A Git panel** — Repository status and commit log in the side panel, opening
  automatically alongside the folder tab once a session has a project.
- **The side panel docks to the bottom** — As well as the right, toggled from the
  panel header, which suits a tall or narrow monitor.
- **Issue links become chips** — GitHub, GitLab, and Jira issue, PR, and MR URLs
  render inline as icon plus `owner/repo#N`, and a Jira link shows the issue's
  details in the side panel instead of sending you away.
- **Feature Previews has its own page** — Preview opt-ins moved out of Developer
  → Config into per-feature cards, and Webhooks moved into Settings rather than
  holding a top-level nav slot.
- **A redesigned session list** — Tighter rows with a colour bar, a status gutter
  and a meta line, so session state is scannable; folders can be dragged onto
  each other to nest them in board view.
- **Crew members keep an activity log** — Each member of a crew gets its own
  space with a persistent log of what it has been doing.
- **Link previews, and previews that explain themselves** — URL unfurls now work
  in your own messages as well as the agent's, and previewing the dashboard's own
  address explains the loop instead of rendering a blank frame.

### Faster

- **The first message no longer stalls** — Embedding thread pinning cuts the
  opening turn's latency from roughly 7.4 seconds to about 350 milliseconds.
- **A cold dashboard load moves a quarter of the bytes** — Pre-compressed assets
  take it from 7.8 MB to 1.85 MB, which is what a remote or tunnelled dashboard
  feels most.
- **Dictation is about twice as fast** on a many-core host, and no longer spikes
  to thirty seconds under load.
- **Streaming is smoother** — Block parsing is throttled during a stream, so a
  long reply no longer builds quadratic pressure as it renders.

### Two new apps, and a store worth browsing

- **Personal Shopper** — Researches real stores on your behalf and recommends
  something only when buying actually helps. It diagnoses the problem first, and
  never touches a cart.
- **Issue Radar Crews** — Put autonomous workers on claimed issues. Each crew
  takes an issue into its own worktree, posts progress to a public claim ledger,
  and pushes a pull request: hands-free from triage to code review.
- **A curated App Store** — Discover renders editorial spotlights, themed
  collections, and category rails with curator artwork, not one flat list.
- **Meetings keeps the transcript** — Stored and shown beside the agent's notes,
  and it survives a reload.
- **Ask Code Review Sage why** — The reviewer stays available after it posts, so
  you can question a finding instead of starting over.
- **Research Lab and Spec Builder pick their own model** — Instead of always
  falling through to your chat default.
- **A public deploy asks first** — Publishing an artifact publicly requires an
  explicit acknowledgement, and an operator can close the path entirely.

### Reach it from anywhere

- **Linux ARM64** — A native aarch64 desktop build, published with an
  architecture check so nobody downloads the wrong one.
- **Windows is a first-class build** — The same targets as macOS and Linux, with
  its own install guide.
- **Summon it from any app** — A system-wide hotkey (Cmd+Shift+K on macOS,
  Alt+Shift+K elsewhere) raises the dashboard. Reconfigurable, or off.
- **Change release channel without reinstalling** — Move between Stable, Insider,
  and Nightly from About, and the gateway restarts in place after an update.
- **Publish it on your tailnet** — `kirocrew tailnet up` puts the dashboard on
  your Tailscale network, reachable from your other devices.
- **Launch a cloud crew from the dashboard** — Remote EC2 provisioning, device
  sign-in included, as a restartable job rather than a CLI session you must not
  close, and `--subnet` pins it into a private subnet.
- **One title bar on GNOME** — On desktops that draw their own decorations the
  duplicate native title bar is gone; the dashboard header does the job.
- **Connect to a gateway you run elsewhere** — A Developer setting stops the
  desktop app from starting its own local one.
- **Keep on Top** — Pin the window above everything else, remembered across
  restarts.

### Voice, terminal, and files

- **Push to talk** — Hold a key to dictate, or tap to latch it on. The key, the
  mode, and a live test strip are in Settings.
- **The terminal docks where you want it** — Bottom or right, opening in the
  session's own project directory, with your preferred shell.
- **Images are kept as artifacts** — Screenshots and diagrams the agent produces
  are preserved with a gallery, a detail page, and metadata.
- **Reveal a file on disk** — Jump from the file viewer to its folder, named for
  the file manager your platform actually has.
- **Mermaid diagrams enlarge** — Click one for a lightbox instead of squinting at
  inline width.

### Channels

- **Dashboard replies mirror back** — An answer you send from the dashboard is
  relayed into the Discord or Telegram conversation it came from.
- **Telegram has a real command menu** — Type `/` for autocomplete, switch models
  with inline buttons, toggle auto-approve, and see markdown tables render as
  tables rather than raw pipes.
- **WeChat accepts attachments** — Photos, voice memos, and documents reach the
  agent instead of being dropped.
- **A channel can file its own sessions** — Point a channel at a named sidebar
  folder and its conversations group themselves there.
- **Too many choices degrade gracefully** — An option list past a platform's cap
  becomes a numbered text list instead of silently losing the extra choices.

### Tools and connections

- **Connecting takes one click** — Connect mints the provider's approval link
  immediately and consent finishes on the card, instead of waiting for a later
  chat to trigger the challenge.
- **Pooling works itself out** — Kiro Crew probes which MCP servers can safely
  share a process. A per-server choice replaces the old global switch and its
  guesswork.
- **Per-agent tool sets** — Assign servers to particular agents so each sees its
  own surface without editing global config, and the agent picker offers the
  project-local agents found in the active session.
- **Tune how tools defer** — Decide how aggressively Tool Search hides tools
  until they are needed, trading context for immediacy.
- **Authenticated custom servers** — Supply request headers when adding a remote
  MCP server, instead of hand-editing a file.
- **`kirocrew policy show` lists the denied-command catalog**, so you can read
  what is blocked without going to the source.

### Autonomy with a governor

- **It knows when the machine is full** — Scheduled jobs defer and new subagents
  are refused when memory is critically low, and the header shows the posture so
  you know before heavy work fails.
- **Each job sets its own time budget** — Up to 24 hours, replacing one fixed
  thirty-minute cap, and a job's instructions can run to 50,000 characters.
- **Read a script job without a terminal** — Its Python source is shown,
  highlighted and read-only, in the job's detail view.
- **Monitoring keeps its schedule** — Talking to a session mid-loop no longer
  restarts the countdown, so checks land when they were meant to.
- **A blip is not a failure** — Transient throttles and server errors retry
  instead of counting toward auto-pause, a success resets the failure count, and
  an unattended loop that loses tool approval says so instead of dying quietly.
- **Subagents ask for permission like the main agent** — A subagent's approval
  request now goes through trust, auto-approve, or a prompt, instead of being
  dropped and leaving the child wedged.

### Memory and knowledge

- **Lessons surface by relevance** — Applicable older corrections stop decaying
  out of context as the library grows, and a lesson keeps its "not this" clause
  as a field of its own.
- **Knowledge spending is bounded** — A sweep budget, per-source rate limits and
  caps, a configurable extraction model, visible per-source cost, the files it
  failed on, and JSON Lines, NDJSON and Org Mode among the formats it accepts.
- **A tidier artifact library** — Sortable columns that remember their order, a
  copy-content button, and a header that stays put while you scroll.
- **Your own skills survive an upgrade** — A skill you wrote whose name collides
  with a bundled one is no longer deleted on startup.

### Security and governance

- **An app sees only its own events** — Installed apps receive the event scopes
  their manifest declares, and can no longer observe your chats, your scheduled
  job results, or another app's activity.
- **Scheduled jobs are re-vetted every run** — Checked against current policy
  each time they fire rather than only when created, and a restored backup can no
  longer smuggle shell commands past the approval system.
- **The memory ceiling covers everything at once** — The cap applies to all
  concurrent agents together, so many small spawns can no longer exhaust the host
  between them.
- **Credentials are scrubbed on the live stream** — Redaction now covers
  real-time output as well as replayed history.
- **A pinned policy floor cannot be lowered locally** — On a governed host the
  policy wins over local configuration, including over the unsandboxed-exec
  opt-in.
- **Memory edits require a recognised session**, closing a path where a forged
  key could delete stored memory.
- **Bring your own identity provider** — Administrators can authorise their own
  OAuth providers by configuration, without waiting for a release.

### Notable fixes

For anyone who wants to know whether their particular annoyance is gone.

**Chat and composer.** Dropping a folder inserts its path instead of uploading
it. A hover preview shows what a collapsed paste chip contains. An abandoned CJK
composition no longer disables Enter until reload, and the side-panel composer is
IME-safe too. Scrolling up through a long history stops skipping messages.
Auto-scroll survives a content shrink. Tool rows animate in and out rather than
teleporting the transcript, and a tool's elapsed timer survives navigating away.
Queued-message controls are visible on light themes, and "run this next" promotes
the card you clicked. A long session title stops pushing the header controls off
screen. Closing the find bar returns focus to the composer. Bold-wrapped links,
and URLs followed by CJK punctuation, render correctly.

**Sessions and stopping.** Stopping a turn stops the session it is actually
running on. A stalled subagent card reports how long it has been idle. A channel
conversation keeps its thread identity when compaction fails or a context
overflow recycles it. A resumed session keeps its pooled MCP servers. A mid-turn
reset can no longer leave two turns interleaved in one session.

**Apps and settings.** Editing agent config in the dashboard no longer breaks the
agent until restart, and an agent spec Kiro CLI rejects is reported instead of
silently degraded. The settings tab strip shows scroll cues and scrolls the active
tab into view. Deep links highlight the right control in every language. An app
installed from a path or from git reports honestly, runs its MCP server on its own
interpreter, and starts its crons on `kirocrew app enable` without a restart. The
skill browser serves the skill you asked for rather than another of the same leaf
name. A folder knowledge source added from the dashboard can now actually be
started. Speech-to-text settings stop offering to install Whisper on a machine
that cannot run it. Notes render markdown tables, follow the active theme, and
remember collapsed folders. Dev Fleet discovers your clone instead of assuming
`~/kirocrew`, reattaches to an in-flight Pull and Build, and can force-remove kept
worktrees.

**Channels and notifications.** A Teams answer is no longer silently truncated
when a send is rate-limited. Slack works in private channels out of the box (the
shipped manifest requests the scopes), surfaces a permission problem instead of
delivering nothing, judges an OPTIONS click against the right turn, evicts the
prior owner when a thread is relinked, and reports its real connect state on the
System page. WeCom recognises a command after the mandatory mention. Discord keeps
a code fence open across message rotation. Notifications deep-link to the item,
stay dismissed when a stale fetch resolves, clear across every open window, and
retire themselves when the skill they refer to is handled.

**Desktop, install, and CLI.** `kirocrew stop` and `restart` find a macOS
framework Python. Ctrl+C exits `kirocrew chat` cleanly. Ctrl+Cmd+F toggles full
screen instead of opening the find bar. The macOS tray icon follows the menu bar's
theme. A failed update's card survives a reload. The installer's probe cannot hang
forever. `kirocrew` commands start up to about 0.8 s faster. A remote instance's
token-mint timeout is configurable for a slow network. A proxy-only host gets its
proxy variables forwarded to the identity check, and a slow SSO refresh no longer
parks you at the first-run gate. The frontend builds against a private npm
registry.

**Security and resources.** `agent.dangerously_skip_permissions` no longer treats
any non-empty string as true, so a `"false"` in config cannot silently grant
blanket approval. MCP gateway daemons no longer leak when their launcher dies.
Computer use costs no backend process on a chat that never uses it. Folder-write
audit lines name the component that made the write.

**Everywhere else.** Every major panel collapses to a usable single pane at phone
width, and the software keyboard no longer covers the composer. History search
works in Chinese, Japanese, and Korean. Session storage loads in seconds and
deletes in bulk. Theme packs report the CSS rules that were dropped and why, and
their declared fonts now actually apply. The Online badge means "tools usable" and
says when it was last checked, and Apply & Restart really mounts a newly installed
server. Doctor warns about missing swap, gives an honest sandbox verdict, points at
the thread that is genuinely stuck, and diagnoses an enterprise registry that has
silently removed the managed tools.

## [0.2.0] — 2026-08-09

The first feature release after launch: a real browser for the agent, four new
built-in apps, a native Windows desktop build, Korean and Japanese interfaces,
setup that no longer assumes Slack, and several hundred fixes from the first
weeks in the open.

### The agent gets a browser

- **Persistent Browser Mode** — Flip one switch in Settings and the agent can
  operate a real browser: navigate, click, type, and fill forms, with the live
  view streaming into the dashboard's Browser panel. Installation happens for
  you and recovers on its own — enabling it never errors out — and the agent can
  also serve browser work from the native embedded view.

### Eight new built-in apps

- **Spec Builder** — a spec-driven development surface: shape requirements into
  a spec, then hand it to the agent to implement.
- **Ops Mission Control** — an autonomous ops first responder with an incident
  board and a knowledge ledger of fix patterns.
- **Crew Companion** — a desk companion that reflects what your agent is doing.
- **Auto-Improvement** — measurement-first self-improvement that proposes,
  lands, and verifies its own changes GitHub-natively.
- **Meetings** — transcribes a live meeting, keeps structured notes and diagrams
  as it goes, and extracts action items you can review afterwards. Recordings
  and notes can now be deleted from the app.
- **Papyrus** — a LaTeX paper editor with a split-pane view, live PDF preview,
  and an AI co-author.
- **Mochi** — a desktop companion that lives on your screen in its own panel,
  watches pages and feeds for you, and plans its day around your schedule.
- **PPTX Maker** — describe the deck you want in chat and get a real `.pptx`
  back, by way of an agent that interviews you and writes a brief, an outline,
  and an art direction first.
- Every one of these is **opt-in**: install it from the App Store and enable it
  before it does anything.
- Installed apps are searchable and launchable from the command palette, and
  third-party apps now run under **per-app trust grants**, with a denial that
  tells you exactly what to do about it.
- **MCP Apps has its own switch** instead of riding the connection-pooling
  toggle, and the shared MCP gateway follows it.
- **Connections** gained a provider registry, so an integration declares what it
  is asking for and its consent URL is validated before you are sent to it.
- Pasting an OAuth return address for an approval that has already expired now
  says so, instead of blaming the paste — a spent approval is told apart from a
  failed delivery, so you know to start a fresh one rather than re-copy a dead
  address.
- Clicking **Connect** now asks for the provider's approval link instead of
  waiting for one, so the card offers it within seconds rather than only after
  some later chat happens to reach that server.
- Code Review Sage works against **GitHub Enterprise Server** hosts.
- An MCP server that authenticates with OAuth now receives the scope list and
  client id in the fields kiro-cli actually reads, so those connections
  authorize instead of silently failing.

### Windows, properly

- The desktop build moved to an **NSIS installer** with an integrated titlebar,
  launcher spawn/stop fixes, and a configurable sandbox tier for agent
  subprocesses. Skills, the usage ledger, and build tooling all learned the
  platform's rules.

### A dashboard you can operate

- **System is now a task manager** — live per-session resource usage, plus a
  **Storage** screen that reports what sessions cost on disk and reclaims space
  to a trash, with an inventory that no longer calls idle sessions "in use".
- **Releases tab** — this changelog, rendered per version in Settings.
- **Webhooks** — named tokens, HMAC signing, and a kill switch for inbound
  automation. The page is still being finished, so it now sits behind a
  per-device **Preview pages** toggle under Developer and is hidden by default.
- Redesigned sidebar folders, drag a session into an open chat to reference it,
  suggested folders for new sessions, consistent empty states with a next step,
  and a notification sound when an approval prompt needs you.
- **Continue instead of retyping** — resume an interrupted turn from where it
  stopped, on any idle session, and recover cleanly from tool-hook blocks and
  failed restores. Queued messages can be reordered before they send.
- The terminal panel pops out into its own window, completes subcommands and
  flags (not just paths), and takes a configurable font.
- **Agent Templates became a two-pane inspector**, and agents defined in the
  project you are working in are discovered alongside your user-level ones.
- **Send a copy of a session to another instance** — hand a conversation, with
  its context, to a different Kiro Crew you run.
- Jira issue URLs and setting references render as **link chips** you can click
  straight through.
- Stale auto-titles refresh in the background, the command palette tells a
  failed scoped search apart from an empty one, sidebar search keeps its
  relevance order, and the chat action footer grows to 40px targets on touch
  devices.
- Bold, italic, and strikethrough now render correctly in **CJK prose**.
- While the agent is waiting on something, the wait shows a **live countdown**
  with a button to end it early instead of leaving you guessing.

### Channels, and setup that no longer assumes Slack

- **`kirocrew setup` stops asking for Slack tokens.** The wizard finishes on the
  dashboard and points at the full set of chat channels; walk through the Slack
  credentials only when you ask for them with `kirocrew setup --slack`. Docs and
  in-app copy describe Kiro Crew as multi-channel rather than Slack-first.
- **Telegram** accepts inbound attachments — images for vision, documents, and
  audio that is transcribed on arrival. Serving **multiple bot accounts per
  gateway** was withdrawn before this release: a second bot is a second inbound
  door, and it is only worth having once a bot can be turned off, given its own
  security posture, and named honestly in the audit log on its own. A
  `telegram.accounts` entry written by an earlier release candidate is preserved
  in config but no longer starts a bot — move the token you want served to
  `telegram.bot_token`.
- A sub-agent's completion now reports back into **non-Slack** parent sessions,
  Discord continues the connected session when a reply arrives, and Slack
  renders an `OPTIONS` prompt as a real control everywhere it appears.

### Voice, language, and models

- **Korean and Japanese** join the dashboard — twelve interface languages.
- **On-device Apple speech-to-text** with live streaming; switch the microphone
  mid-recording; dictation lands at the cursor.
- The model picker shows each model's **credit multiplier** and scopes itself to
  what the account can actually use; background and sub-agent work take a
  **configurable per-role model** and reasoning effort.

### Autonomy with a governor

- Sub-agents can be steered with queued follow-ups, scoped to exactly the
  context a task needs, and report completions as cards in the chat.
- Monitoring loops accept a **wall-clock runtime budget**; cron jobs group into
  collapsible folders and start from a **template gallery** of 15 presets.
- Skills show their **per-injection context cost** on a budget screen, can opt
  out of injection, and the knowledge library adds documents automatically,
  dedupes per document, and honors `.kiroignore`.

### Diagnostics and trust

- **Report a Problem** collects a support bundle from the CLI or the UI, and
  every error message carries an "Ask the agent" hand-off.
- Loopback requests no longer leak the internal secret to a proxy; sensitive
  paths and credential redaction got faster without getting looser.
- The ACP runtime survives oversize output frames, worker sessions are no longer
  reaped as orphans, and `kirocrew update` works for wheel and `cli.sh` installs.
- A refusal from one of **your own** deny patterns can carry your note
  explaining it, and the seven always-on git-publish rules now render locked in
  Settings instead of offering a toggle that never took effect.
- The gateway **refuses to boot when its data home cannot persist state**,
  rather than running and losing your work silently.
- The tool-approval window and the watchdog's stall windows are both bounded by
  the turn ceiling, so neither outlives the turn it belongs to.

Plus roughly 280 further fixes across the dashboard, chat, the chat channels,
ACP transport, history consolidation, packaging, and CI.

## [0.1.3] — 2026-08-07

A hot patch for model entitlement: the model picker scopes itself to what the
account can use, a model the account cannot use is never sent, and an
unavailable model is reported as an access problem instead of a capacity error
or a raw JSON-RPC dump.

## [0.1.2] — 2026-07-30

First public release of KiroCrew — an open-source personal AI agent that runs on
your own machine, driving [kiro-cli](https://kiro.dev) over the Agent Client
Protocol. Install it, sign in once, and it is yours: no server to rent, no
account to create, and your conversations, memory, and files stay on your disk.

### Chat from wherever you already are

- **One agent, ten ways in** — A web dashboard, a native desktop app, a terminal
  CLI (`kirocrew chat`, plus a full TUI), and bots for **Slack, Discord,
  Telegram, Microsoft Teams, Webex, WeCom (企业微信), and WeChat** all drive the
  same gateway with the same memory and the same tools. Start
  something at your desk, follow up from your phone. Each Slack thread or
  Discord DM is its own isolated session, and a dashboard session can be handed
  off to a Slack thread and stay in sync both ways.
- **A dashboard built for long sessions** — Multiple concurrent chats with
  auto-generated titles, live streaming tool status, and a context-usage ring.
  Edit and resend an earlier message, rewind a conversation to any point, fork a
  session into a new tab with its full context, or regenerate a reply and browse
  the variants. Organize with project folders, tags, Trello-style columns, and
  per-session colors; search across every session by content. 18 color themes,
  a Monaco code editor, `@filename` fuzzy file attach, and an incognito mode
  whose sessions never write to memory.
- **Speak and be spoken to** — Live streaming speech-to-text over WebSocket,
  voice memos transcribed on arrival, and local Piper text-to-speech for replies
  with no cloud round-trip.
- **Ten languages** — The interface ships in English, German, Spanish, French,
  Italian, Portuguese, Russian, Hindi, Bengali, and Chinese.

### Work that continues while you are away

- **Unattended multi-step tasks** — Hand it a spec and it decomposes, executes,
  tests, and retries (`kirocrew run TASK.md`), designed for 10+ hour runs. It
  checkpoints to disk, so a crash or Ctrl+C resumes where it stopped; if
  kiro-cli dies it rebuilds the session and carries on; a watchdog catches
  stalls; and an LLM reviewer checks the result against the spec before calling
  it done. Failed steps become lessons it keeps.
- **Autopilot** — A per-session toggle that turns ordinary chat into
  plan-then-execute, with visible, editable plans, for when a request is bigger
  than one turn.
- **Cron scheduling** — Recurring jobs with per-job timezones, skip-dates for
  holidays, per-job timeouts, and jitter to spread load. Each job chooses
  whether it remembers the previous run. A job that finds a broken build at 3am
  can fix it and tell you over breakfast.
- **Parallel subagents** — Split one job across background agents
  (`kirocrew spawn run`), blocking or fire-and-forget, with progress visible in
  the chat header and completions delivered back into the conversation.
- **Dynamic workflows** — For work too structured for one agent, an authored
  Python script drives many agents through fan-out, pipelines, and
  judge-and-verify stages. An agent will usually write the script for you from a
  plain-English goal.
- **Proactive push** — The agent can pause mid-session to poll something, or
  register a webhook so an external system (CI, an alert, an inbox) wakes it up
  later.

### It remembers, and it learns

- **Memory that survives restarts** — Preferences, project context, and daily
  conversation history persist and are searched both by keyword and by meaning.
  Embeddings run **locally and in-process**, so nothing leaves your machine to
  make memory work. A graph explorer shows how memories relate.
- **Corrections stick** — Correct the agent once and it is kept as a lesson
  injected into every future session, so the same mistake does not return next
  week.
- **Knowledge Library** — Ingest your own documents and code into a searchable
  personal knowledge graph the agent can consult.
- **Snapshot and restore** — One command backs up config, memory, lessons,
  crons, skills, and history; restore all of it or just selected components,
  with a dry-run preview.

### Extend it

- **Apps, with six built in** — An App Store in the dashboard, an `app.json`
  manifest, TypeScript and Python SDKs, and gateway lifecycle hooks. Shipping in
  the box: **Auto Research** (multi-cycle research campaigns that keep going
  after you walk away), **Code Review Sage** (reviews each changed file of a PR
  in its own agent session), **Issue Radar** (GitHub/GitLab triage that
  remembers its notes), **Workflows**, **File Explorer**, and **Dev Fleet**.
- **Skills** — Plain markdown files that teach the agent a workflow, loaded
  automatically when a message matches or on demand when it decides it needs
  one. Twelve ship built in; write your own with no code and no rebuild.
- **Any MCP server** — Discover, probe, enable, and disable MCP servers from the
  dashboard. KiroCrew's own capabilities are exposed the same way, so the agent
  calls structured tools instead of shelling out.
- **Artifacts** — Documents, code files, and interactive widgets with a stable
  identity, version history, and a dashboard library. Deploy a webapp artifact
  to **your own** AWS account and get a public HTTPS link with a TTL.

### Drive your desktop, not just a browser tab

- **Computer use** — The agent can read a native application through the
  accessibility layer and operate it: take a window as a numbered outline of its
  buttons, fields, and rows, then press, type, set a value, scroll, or drag.
  This reaches work with no web UI — pulling a figure out of a spreadsheet,
  walking a desktop-only internal tool, reading an error dialog and telling you
  what it says. **Your mouse pointer never moves by accident**: actions are
  delivered to the target app, so a background window works without stealing
  your cursor or focus, and the one path that does take your real pointer has to
  be named explicitly by the model — the automatic choice never resolves onto it.
  **Off by default and macOS-only in this release**; enable it in Settings →
  Computer Use. Password fields are never read and a window holding one is never
  photographed, destructive-command-shaped text is refused rather than typed, and
  every call — allowed or refused — is written to the audit log.
- **Browser automation** — Playwright-driven navigation, form filling, and
  screenshots, including the ability to look at its own front-end changes and
  judge them.

### Security you can reason about

- **An OS sandbox you can switch on** — kiro-cli subprocesses can be confined by
  Linux namespaces or macOS Seatbelt, with three modes controlling which
  credential directories are even visible. This ships **opt-in**: the default
  (`agent.sandbox: "off"`) defers to whatever sandboxing kiro-cli applies itself,
  so set `agent.sandbox` to `"auto"` to have KiroCrew wrap the subprocess.
- **Layered controls** — 137 built-in denied-command patterns that hold even in
  YOLO mode, credential redaction scanning everything the model emits, blocked
  access to `~/.aws` and `~/.ssh`, XSS sanitization with CSP, and an audit log of
  every command.
- **A ceiling the agent cannot raise** — A two-level governance model
  (`POLICY ∩ PROFILE`, tightest-wins) enforced at KiroCrew's own tool gate. The
  policy files live where the agent can neither read nor write them, so a
  prompt-injected agent cannot widen its own limits. Tool calls are auto-approved
  by default (`agent.approval_mode: "auto"`) with the deny and governance gates
  still applied first — set it to `"interactive"` to be asked before each call.
  The dashboard is loopback-only and the Slack bot is locked to its owner.

### Run it your way

- **Install however suits you** — A signed and notarized universal macOS DMG, a
  Linux AppImage, a multi-arch Docker image for always-on servers, and a
  `pip`-installable wheel. The desktop app bundles its own Python, so end users
  need no toolchain. Runs on **macOS, Linux, and Windows**.
- **Three release channels** — **stable** is the default; **insider** gets
  release candidates a week or two early and is a switch away in Settings, since
  the two share one app and just follow different update lanes; **nightly**
  tracks the latest code and installs alongside your production app rather than
  replacing it, so you can run both. The desktop app updates itself, and nothing
  downloads or installs without you asking.
- **Always on** — Install as a systemd or launchd service, and manage several
  remote instances (dev boxes, EC2, a home server) from one hub over SSH.

### For app developers

- **`ctx.cron` mutators stay synchronous, with `*_async` siblings.** The App Kit
  surface (`add_job` / `remove_job` / `update_job` / `remove_all`) is
  synchronous, as published. Called from a genuinely loop-less context (CLI, MCP
  process, worker thread — what apps overwhelmingly use) they run inline as
  before. Called from a **running event loop** — an on-loop `on_startup` hook or
  route handler — they now raise `CronSyncOnLoopError` instead of parking the
  gateway loop for the cron-store lock window and stalling chat, timers, and
  heartbeats for every session. Migration is one line:
  `ctx.cron.add_job(...)` → `await ctx.cron.add_job_async(...)`, identical
  arguments and return value. The error is raised before any mutation, so a
  refused call never half-applies.

### Notes

- **kiro-cli is required** — KiroCrew orchestrates it. `kirocrew setup` walks you
  through installing and signing in; `kirocrew doctor` verifies the whole wiring.
- **Data lives in `~/.kiro/crew`** — override with `KIROCREW_HOME`. Installs
  using the earlier `~/.kirocrew` layout migrate automatically on first launch.
- **The dashboard defaults to `http://localhost:5476`** — override with
  `KIROCREW_PORT`.
- **Optional extras** — speech-to-text needs `pip install kirocrew[voice]`; the
  OS sandbox is POSIX-only; computer use is macOS-only in this release.
