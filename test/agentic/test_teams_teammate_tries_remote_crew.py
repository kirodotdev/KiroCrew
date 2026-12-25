"""Story teams-teammate-tries-remote-crew, for an AI tester. It has no gate, so it only reports. README.md says how to read it.

A program made this file. Edit it here when it is wrong: the program stops at a file that somebody
changed, and the change goes into its source first.
"""

from kiroagentic import agentic


@agentic.story(
    priority="P1",
    sign_in="idc",
    preconditions={
        "build": """
            0.14.0 nightly on both machines: 0.14.0.dev20261116061021 (desktop app
            0.14.0-nightly.20261116t061021) or a later 0.14.0 nightly
        """,
        "connection": """
            Remote Crew over AWS SSM Session Manager (refused by design for a teammate), then the
            AWS SSM Shared Crew invite on port 5477; no Kiro relay
        """,
        "host": """
            The shared Crew's host, an SSM managed node whose SSM Agent is Online. Kiro Crew running
            and signed in to Kiro by the owner, first run finished, Shared Crew preview and "Let
            teammates join over AWS SSM" on.
        """,
        "teammate": """
            The teammate's laptop. The Kiro Crew desktop app installed and signed in with the
            teammate's test identity, remote crew management off, AWS CLI v2, the Session Manager
            plugin, and a staged profile that may only start a Session Manager session on the host
            with the Kiro-Crew-Shared-Crew-5477 document.
        """,
        "owner_login": "the owner's Identity Center user, whose Kiro profile can run chats",
        "teammate_login": """
            the teammate's Identity Center test user on the teammate's own app; on the host, the
            teammate is named by the invite
        """,
    },
    operator_steps=[
        """
        Before the story, check in Systems Manager that the host is a managed node whose SSM Agent
        is Online, and that your AWS account holds the Kiro-Crew-Shared-Crew-5477 Session document
        and the teammate profile's policy as the remote-and-mobile guide gives them.
        """,
        """
        Before the story, on the host: install the 0.14.0 nightly pinned with the one-line install,
        sign it in to Kiro as the owner, finish the first run, turn on Shared Crew in Settings →
        Developer → Feature previews and "Let teammates join over AWS SSM" in Settings → People →
        Advanced, restarting after each. The AWS SSM view in People → Invite… must say it is ready.
        """,
        """
        Before the story, on the teammate's laptop: install the desktop app from the same nightly
        and sign it in with the teammate's test identity.
        """,
        """
        Give the teammate the host's instance id, its Region and the name of the AWS profile to use,
        as a colleague would. When the story asks, make the owner's invite on the host and hand its
        message over; never paste the invite link into the report.
        """,
    ],
    known_issues="#32117 #37525",
    also={"persona": "new-user", "placement": "remote-ssm"},
)
@agentic.machines("ubuntu-24.04-desktop-ssm", "laptop-linux-teammate-aws")
@agentic.budget(minutes=35)
@agentic.variant(
    "profile-in-other-region",
    change="""
        The teammate's AWS profile defaults to a different Region from the host's, and the teammate
        leaves the Region field at the profile's default. The message must name the Region the
        instance was looked for in and say to use the host's Region, not blame the SSM agent ("SSM
        lists no managed node with this id in this AWS account and region." is today's closest
        copy).
    """,
)
@agentic.variant(
    "windows-teammate",
    change="""
        The teammate's laptop is Windows 11 with the desktop app. The same expectations hold on its
        Remote Crew page, and the invite's command runs in Windows PowerShell as printed.
    """,
    machines=["ubuntu-24.04-desktop-ssm", "laptop-windows-teammate-aws"],
)
@agentic.variant(
    "profile-in-other-account",
    change="""
        The teammate's AWS profile signs in to a different disposable test account from the host's,
        one where it may start Session Manager sessions, and the Region the teammate enters is the
        host's. Connect and Diagnose must say that no instance with this id was found in the AWS
        account this profile signs in to, and to use a profile for the account the instance is in,
        naming the profile, never an account id; they never say the instance is unreachable, that
        its SSM agent may be offline, or that the gateway is down. At step 5 the teammate runs the
        invite's command with the staged profile for the host's account. Today one message covers
        both a wrong account and a wrong Region ("SSM lists no managed node with this id in this AWS
        account and region." starts it, read in this build); record whether the teammate could tell
        which of the two it was.
    """,
)
def test_teams_teammate_tries_remote_crew(tester):
    """I try to add my team's shared Crew as a Remote Crew, and am sent to the Shared Crew invite

    As a teammate told that our team's Crew runs on a certain EC2 instance, I want Kiro Crew to tell
    me plainly when Remote Crew is not my way in and to point me to the owner's Shared Crew invite,
    so that I do not chase an SSM agent or an IAM role that are fine.
    """
    tester.play("""
        As the teammate, in your own desktop app, open Settings → Remote Crew. Turn remote crew
        management on if it is off, and do what it asks to apply that.
    """)
    tester.play("""
        Choose Add remote crew. Pick AWS SSM Session Manager, enter the host's instance id as the
        SSM target, your AWS profile and the Region, leave the other fields at their defaults, and
        add it. Then press Connect.
    """)
    tester.play("Read the result. Press Diagnose and read what it says.")
    tester.play("""
        From the Remote Crew page and the docs it links to, find out how a teammate is meant to get
        into someone else's Crew.
    """)
    tester.play("""
        Ask the owner for access. As the owner, on the host, make an AWS SSM invite for the teammate
        in Settings → People → Invite… (Make link) and hand over the message. As the teammate, run
        its command and open its link.
    """)
    tester.play("As the teammate, remove the Remote Crew you added in step 2.")

    tester.check("""
        When the teammate's AWS profile cannot reach the machine as a Remote Crew, Connect and
        Diagnose say so in plain words, that this profile is not allowed to open a Remote Crew
        session or run commands on that instance. They never say the instance is unreachable or that
        its SSM agent may be offline while the host's SSM Agent is Online (#32117).
    """)
    tester.check("""
        The messages show no AWS account id, role ARN or session name, and are laid out to be read,
        not a few words per line.
    """)
    tester.check("""
        The Remote Crew page, or Diagnose, tells someone reaching another person's Crew to ask its
        owner for a Shared Crew invite, rather than to change the instance's role, install anything
        on it, or widen their own IAM policy.
    """)
    tester.check("""
        With the owner's invite, the same AWS profile, unchanged, opens the Crew on port 5477.
    """)
    tester.check("""
        Nothing the teammate tried changed the host: no dashboard token was made there, and the
        owner's People list shows only the invited teammate.
    """)
    tester.check("Removing the failed Remote Crew leaves the teammate's app as it was.")

    tester.look_for("""
        Today's Connect copy can start "IAM denied ssm:StartSession for this target:" followed by
        AWS's own text, and Diagnose can read "The SSM target isn't a reachable managed node — check
        that the instance is running with the SSM agent online, that its instance profile grants
        AmazonSSMManagedInstanceCore, and that your AWS profile/region and ssm:StartSession
        permissions are correct."; record which shows.
    """)
    tester.look_for("""
        Whether the restart the remote crew management switch needs is said before it is flipped.
    """)
    tester.look_for("""
        Whether Settings → Remote Crew mentions Shared Crews at all on this laptop: its Shared Crews
        card (#37525) shows only where Shared Crews over the relay are set up.
    """)
