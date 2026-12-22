# HyperDesk OS

A free AI desktop for Windows that runs on your own PC. The model runs on your computer, so your conversations stay on it. Made by [SilvaDes](https://silvades.com).

![HyperDesk OS on a fresh install: the Home page, the sidebar, and two SilvaDes ad cards](docs/hyperdesk.png)

**[Download the latest release](https://github.com/benjaminhoffman-bit/hyperdesk-os/releases/latest)** (the `HyperDesk-OS-<date>.zip` file under Assets).

## New in the 2026-12-22 build

- A new layout: a Home page, one Settings page, and a window that also works at half your screen.
- **Search** (Ctrl K) finds pages, and old chats by name. Back, Forward and F5 work.
- What you were typing in the message box, in What the AI knows or in Quick edit is still there when you come back from another page. F5 clears it.
- A running Quick edit shows at the top of every page, with a Stop button.
- Post trends takes YouTube Studio's `.zip` as it comes, and says in words what did better or worse than your usual.
- Stopping a second Quick edit of the same recording no longer ruins the video the first one made.
- Some names changed: Knowledge is now **What the AI knows**, Apps & APIs is **Connections** (in Settings), and Local web is **Web search**.

## Security fixes since October (2026-12-21 build)

- Opening a folder in Claude Code, Codex or Qwen Code now starts the installed program by its full path. Before, a program with the same name inside that folder could have run instead. This affects the October build, so please update.
- Text you paste can no longer trigger a desk action or save a note because one of its lines reads like a command.
- HyperDesk's local server now refuses every action this build doesn't include, and checking a project's git status can't start a program named in that project's settings.
- Web search blocks two more kinds of non-public network address.

Also: two months of fixes to chat, files, Quick edit, Post trends, Game Mode and Lights, a new icon, and corrected SilvaDes ads.

## What you need

- Windows 10 or 11, 64-bit.
- About 15 GB of free disk space. The model alone is about 7 GB.
- An NVIDIA graphics card with 8 GB or more of video memory is recommended. It works without one, just slower.
- An internet connection for the install. After that, chat works offline.

## Install

1. Download `HyperDesk-OS-<date>.zip` from [Releases](https://github.com/benjaminhoffman-bit/hyperdesk-os/releases/latest).
2. Right-click the zip and pick **Extract All**.
3. Open the extracted **HyperDesk OS** folder and double-click **Install.cmd**.
4. Windows may warn that the publisher can't be verified. That is because the script isn't code-signed. Click **Run** (or **More info**, then **Run anyway**).
5. Type the name HyperDesk should call you, or press Enter to use your Windows name.

The installer needs no admin rights. It works for your Windows user only and shows each step as it goes. If Python or Ollama is missing, it installs it with winget and accepts its license terms for you (Python: PSF license, Ollama: MIT).

| Step | What happens |
|---|---|
| 1. Python 3.12 | Uses yours if it is there, otherwise installs it for your user with winget |
| 2. Disk space | Warns if you have under 15 GB free |
| 3. Copy | Puts HyperDesk in `%LOCALAPPDATA%\HyperDesk` |
| 4. Your name | Saves it in HyperDesk's settings |
| 5. Ollama | Uses yours if it is there, otherwise installs it for your user with winget, then starts it |
| 6. Graphics card | Shows your NVIDIA card and how much video memory it has |
| 7. The model | Downloads `gemma4:12b-it-qat` (about 7 GB, it can also read images) and names it `fast`, `code`, `daily` and `vision`. If you already have models with those names, they are kept as they are |
| 8. Shortcuts | HyperDesk, HyperDesk Home Base and HyperDesk Game Mode in the Start menu and on the desktop, HyperDesk Lights in the Start menu, plus Uninstall HyperDesk |
| 9. Start | Opens HyperDesk |

The first answer takes longer while the model loads into memory (often 30 to 60 seconds). After that it is quick.

## What it does

- **Chat** with the model on your PC. Pick Auto, This PC, or Local team (a draft, a review and a final answer, all on your PC).
- **Documents**: attach a PDF, Word, Excel or PowerPoint file and ask about it, or ask for a file ("make a pdf of this", "convert this to word"). New files go to `%LOCALAPPDATA%\HyperDesk\workspace\files` and never overwrite your originals.
- **What the AI knows**: save facts and notes HyperDesk should use in its answers, and press Wrap up in a chat to turn it into a note for next time. Nothing is saved there unless you press Add or Save, or start a message with "remember:" or "remember that".
- **Web search** (off until you switch it on): the local model can do one Bing search and read up to two public pages to answer.
- **Home Base**: a small window with health checks, the graphics card and the loaded models, and Stop all AI.
- **Post trends**: export your posts from TikTok Studio (CSV), YouTube Studio (its `.zip` as it comes) or Meta Business Suite (CSV) and drop the file on the page, which shows the steps for each. It says in words which hashtags, days and times did better or worse than your usual (YouTube's file has no times of day), then shows the tables and your best posts. The last report stays on your PC until you clear it. The file never leaves your PC, and no account sign-in is needed.
- **Game Mode** (Start menu): before a game, it lists your open apps, ticks the bigger ones that can go (200 MB of memory or more), and asks them to close the way clicking X does, so each one can ask you to save first. An app with no window may keep running. It then stops the local AI and closes HyperDesk, so the game gets the graphics card. It never closes Windows itself, anti-cheat, Discord, music apps, game launchers, screen readers, the common driver helpers, password managers, or sync and VPN apps: those show under Keeping instead. Untick anything else you want to keep.

Optional, if you want them:

- **Claude Code**: if you have a Claude plan, install Claude Code and sign in. You can then pick Claude for bigger questions; Auto never sends anything to it by itself.
- **Free online AI**: get a free Groq API key at [console.groq.com](https://console.groq.com) and save it in **Settings, Connections**. For another OpenAI-compatible provider, change `url` and `model` under `[free]` in `%LOCALAPPDATA%\HyperDesk\AgentOS\config.toml`.
- **Gemini**: save your own Gemini API key from [Google AI Studio](https://aistudio.google.com/) in **Settings, Connections**.
- **Quick edit**: pick a recording and it cuts out the frozen, silent pauses. Under **More edits** you can cut the start, the end or a part. Or press **Type commands instead** and write one edit per line: `trim start 5`, `cut 2:10-2:40`, `speed 4:00-6:30 2`, `transition fade`. It makes a landscape video, a 1080x1920 vertical one, or both. There's no AI in it, and it runs on your PC. It needs FFmpeg: run `winget install Gyan.FFmpeg`, then press **Check again** on the page.
- **Lights** (Start menu): one color and brightness for your PC's RGB lights, through [OpenRGB](https://openrgb.org). Install OpenRGB yourself and open its SDK Server tab. Keep the host at `127.0.0.1` and the port at 6742, click Start Server, then click Rescan in Lights.
- **Voice input**: the mic button appears when Open WebUI (with its faster-whisper) is installed through uv. Without it, it stays hidden.

## The ads

This free build shows small ads for SilvaDes, my business: one card in the sidebar and one on Home. They are built into the app. Nothing is downloaded or stored for them. A click opens silvades.com, or SilvaDes on TikTok, in your browser. The silvades.com links tell the site they came from HyperDesk and which ad, nothing about you.

## Privacy

- HyperDesk listens only on your own PC (`127.0.0.1`), and its page needs a key that changes every time it starts.
- Your chats, saved notes and settings stay in `%LOCALAPPDATA%\HyperDesk`. The look you pick and your last Post trends report are kept by Edge on this PC. Before you uninstall, use **More**, **Clear this report** on Post trends.
- Nothing goes to the cloud unless you set it up and pick it: Claude Code, free online AI or Gemini. Free online AI and Gemini get what you type and the earlier messages in that chat, including answers that used your saved notes. Files you attach and the notes themselves are never sent to them. For something private, start a new chat.
- Web search, when you switch it on, sends a search built from your current question to Bing and opens up to two public pages from your PC. Attachments, saved notes and earlier messages are never part of it.
- Quick edit, Post trends, Game Mode and Lights never use the internet. Lights talks only to OpenRGB on `127.0.0.1`.

## Update

Download the newer zip and run its **Install.cmd**. It keeps your chats, your saved notes, your name and the free online AI's address. It replaces `config.toml` with the new one and saves your old one next to it as `config.toml.bak`, so you can copy back any changes you made.

## Uninstall

Start menu, **Uninstall HyperDesk** (or run `Uninstall.cmd` in `%LOCALAPPDATA%\HyperDesk`). It removes HyperDesk and everything in that folder, including your chats, saved notes and the files and videos it made in `workspace\files` and `workspace\videos` (move any you want to keep first). Ollama, Python and the model stay, because other apps may use them. The uninstaller prints the commands to remove those too, if you installed them only for HyperDesk.

## Troubleshooting

| Problem | What to do |
|---|---|
| Install.cmd says to unzip first | You opened it inside the zip. Right-click the zip, Extract All, then run Install.cmd from the extracted folder. |
| "winget" is missing, or Python or Ollama will not install | Install [Python 3.12](https://www.python.org/downloads/windows/) and [Ollama](https://ollama.com/download) yourself, then run Install.cmd again. On Windows 10, App Installer from the Microsoft Store brings winget. |
| The model download fails | If it says the model needs a newer Ollama, update Ollama from [ollama.com](https://ollama.com/download) (or `winget upgrade -e --id Ollama.Ollama`). Otherwise check the internet connection. Then run Install.cmd again. It picks up where it stopped. |
| "The AI on this PC is not running" | Press **Start it** under the message box, or open Ollama from the Start menu, then send your message again. |
| Answers are slow | Close games and other apps that use the graphics card. Without an NVIDIA card with 8 GB or more, answers are slower. |
| The uninstaller says the folder is not an install | Use Start menu, Uninstall HyperDesk. The copy in the unzipped download folder is the installer, not the install. |

## What's in this repo

The release zip's files (the main ones are shown), plus `README.md`, `.gitattributes`, `.gitignore` and `docs/` for this page:

```
Install.cmd            double-click to install
README.txt             these instructions, short
LICENSE.txt            the license
app/
  setup.ps1            the installer and uninstaller
  Uninstall.cmd        runs setup.ps1 -Uninstall
  Stop AI.bat          ends Ollama and HyperDesk
  bin/unload-ai.cmd    unloads the models from memory
  AgentOS/             the app (Python 3.12 and its standard library; voice uses Open WebUI's faster-whisper)
    hyperdesk.pyw      HyperDesk's local server; opens the app window
    hyperdesk.html     the app's page
    homebase.pyw       Home Base
    gamemode.pyw       Game Mode
    lights.pyw         Lights
    quick_edit.py      Quick edit
    post_trends.py     Post trends
    agent_os.py        routing, the local models, health checks
    config.toml        the settings
    assets/            icons, fonts, silvades.js (the ads)
```

## Made with

- [Ollama](https://ollama.com) runs the model. The installer installs it from its publisher.
- Google's Gemma 4 model, from the [Ollama library](https://ollama.com/library/gemma4). Its own terms apply.
- [Python 3.12](https://www.python.org).
- The fonts Oxanium and IBM Plex, under the SIL Open Font License 1.1 (the license texts are in `app/AgentOS/assets/fonts`).

## License

Free to download, install and use. Please don't sell it or share changed copies. The details are in [LICENSE.txt](LICENSE.txt).

## Contact

[silvades.com](https://silvades.com) · benjaminhoffman@silvades.com · @silvadesllc on TikTok and Instagram
