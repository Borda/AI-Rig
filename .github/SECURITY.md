# Security policy

## Reporting a vulnerability

Please do not post exploit details, credentials or private data in a public issue.

Use GitHub's private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability**. Say which plugin and version is affected and what an attacker gains. Only the maintainer can see the report.

If the **Report a vulnerability** button is missing, the feature is switched off. Then:

1. Open a [GitHub issue](https://github.com/Borda/AI-Rig/issues/new/choose) titled `Security: <plugin or area>`.
2. Name the plugin and version and say you hold details, and leave the details out.
3. The maintainer replies on the issue with a private way to send them.

## What counts

AI-Rig installs hooks, skills and permission entries into coding agents that run shell commands. Reports of these kinds are in scope:

- a hook or helper that deletes, overwrites or sends data outside what its README says;
- a permission entry that approves more than its plugin needs, or a guard that can be bypassed;
- untrusted text (an issue, pull request, web page or file) that makes a workflow run a command or widen a permission;
- a credential written to a log, report or artifact.

Behaviour that a plugin README already documents as a limit, such as a text classifier being a speed bump and not a sandbox, is a known limit and not a vulnerability by itself. A report that shows the limit being worse than documented is welcome.

## Supported versions

Only the latest release of each plugin on `main` receives fixes. The marketplace tracks `main`.

## What to expect

The maintainer works alone, so response times vary and no fixed time is promised. A fix ships with a changelog entry that names the behaviour and its user-visible effect.
