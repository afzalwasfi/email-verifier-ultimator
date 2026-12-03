<div align="center">

<img src="assets/icon.png" alt="Email Verifier Ultimator icon" width="96">

# Email Verifier Ultimator

**Check whether an email address exists without sending it a message.**<br>
Free Windows app. No account, API key or credits.

![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-C8161D)
![Python](https://img.shields.io/badge/python-3.8%2B-C8161D)
![Dependencies](https://img.shields.io/badge/dependencies-none-C8161D)
[![License: MIT](https://img.shields.io/badge/license-MIT-C8161D)](LICENSE)

### [Download the Windows installer](https://github.com/afzalwasfi/email-verifier-ultimator/releases/latest/download/EmailVerifierUltimatorSetup.exe)

<img src="docs/screenshot.png" alt="The app showing a list of checked addresses, colour-coded by result" width="850">

</div>

## Features

- Paste a list, or import a CSV or text file
- Clear result and reason for every address
- Detects catch-all domains, full mailboxes and throwaway addresses
- Filter, sort, copy the good addresses, or export to CSV
- Tells you when your network is blocking mailbox checks
- Also works from the command line

## Install

1. [Download the installer](https://github.com/afzalwasfi/email-verifier-ultimator/releases/latest/download/EmailVerifierUltimatorSetup.exe) and run it. It doesn't need administrator rights.
2. If Windows shows a SmartScreen warning, choose **More info**, then **Run anyway**. The installer isn't code-signed.
3. Open the app, paste your addresses and press **Verify**.

## What the results mean

| Result | Meaning | Score |
|---|---|---|
| **Deliverable** | The mail server confirmed the mailbox. Safe to send. | 90–100 |
| **Risky** | Uncertain: catch-all domain, full mailbox or throwaway address. Higher is better. | 10–70 |
| **Undeliverable** | Bad format, no such domain, or no such mailbox. It will bounce. | 0 |
| **Unknown** | The server gave no usable answer. | none |

## How it works

```mermaid
flowchart LR
    A[Address] --> B{Valid format?}
    B -- no --> U[Undeliverable]
    B -- yes --> C{Domain accepts mail?}
    C -- no --> U
    C -- yes --> D[Ask the mail server<br>about the mailbox]
    D -- no such mailbox --> U
    D -- refused or no answer --> N[Unknown]
    D -- accepted --> E{Accepts a made-up<br>address too?}
    E -- yes or unclear --> R[Risky]
    E -- no --> G[Deliverable]
```

The app starts the same conversation a mail server would (`MAIL FROM`, `RCPT TO`), then hangs up before any message is sent.

## Limitations

> [!IMPORTANT]
> Mailbox checks need outbound **port 25**. Most VPNs and many internet providers block it. The app detects this and still checks formats and domains, but most other addresses come back **Unknown**.

- **VPN on?** Turn it off and press **Recheck network**. If you use split tunneling instead, the VPN's kill switch may block the app completely.
- **Microsoft 365 addresses** often come back **Unknown** from home connections, because Microsoft refuses IP addresses on the Spamhaus blocklist.
- **Large lists:** the app has no limit, but mail servers may block an IP address that asks about too many mailboxes. Keep the delay on and split up big lists.

Only check addresses you have a legitimate reason to contact.

<details>
<summary><b>Privacy</b></summary>

- There's no server behind this app. Addresses are sent only to the mail servers that handle them.
- If your own DNS can't answer, the app looks up the domain (not the full address) through Cloudflare, Google or Quad9.

</details>

## Command line

`verify_email.py` needs only Python 3.8 or later.

```bash
python verify_email.py someone@example.com
python verify_email.py -f contacts.csv --csv results.csv
python verify_email.py someone@example.com --json
```

Run `python verify_email.py --help` for all options. Setting `--helo` and `--from` to a domain you own can get more servers to answer.

## Build from source

You need Windows, Python and [Inno Setup 6](https://jrsoftware.org/isinfo.php).

```powershell
git clone https://github.com/afzalwasfi/email-verifier-ultimator.git
cd email-verifier-ultimator
pip install pyinstaller pillow
powershell -ExecutionPolicy Bypass -File build.ps1
```

The installer is saved to `dist_installer\EmailVerifierUltimatorSetup.exe`.

To run the app without building it, use `python email_verifier_gui.py`. To run the tests, use `python -m unittest`.

| File | Purpose |
|---|---|
| `email_verifier_gui.py` | Desktop app |
| `verify_email.py` | Checker and command line |
| `installer.iss`, `build.ps1` | Installer setup and build script |
| `make_icon.py` | Draws the icon |
| `test_*.py` | Tests |

## Credits and license

Made by **Afzal** ([@afzalwasfi](https://github.com/afzalwasfi)). Released under the [MIT License](LICENSE).
