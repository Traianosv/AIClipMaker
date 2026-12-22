<div align="center">

# 🎬 AI Clip Maker

**One long video in. Ranked, captioned, ready-to-post vertical clips out.**

Turn podcasts, interviews, reaction videos and game streams into TikTok, YouTube Shorts and Instagram Reels clips,
on your own computer, with free AI models and your own API keys. Follow a channel and its new videos become clips
by themselves. Polish them in a built-in, CapCut-style video editor, approve them, and they are posted on schedule.

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-backend-009688?logo=fastapi&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![FFmpeg](https://img.shields.io/badge/FFmpeg-render-007808?logo=ffmpeg&logoColor=white)
![MCP](https://img.shields.io/badge/MCP-server-8A2BE2)
![Languages](https://img.shields.io/badge/captions-EN%20%7C%20EL-blue)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

[Quick start](#quick-start) · [Features](#features) · [From a script](#videos-from-a-script) · [Channels](#channels-clips-without-a-click) · [Studio](#studio-a-video-editor-built-in) · [Posting](#posting-approve-schedule-measure) · [How it works](#how-it-works) · [MCP](#use-it-from-an-ai-assistant-mcp)

</div>

<img src="docs/screenshots/studio.gif" alt="The Studio editor playing a clip: timeline with video, captions, text, image and music tracks" />


## Why

<img src="docs/screenshots/clip.gif" align="right" width="230" alt="An exported clip: word-by-word captions, hook headline, logo, text layers and a sticker" />

Clipping a 2-hour podcast by hand takes an afternoon. AI Clip Maker watches the whole thing, finds the moments
that work on their own, scores them like an editor would, reframes them to 9:16, burns in animated captions and
hands you a posting kit, usually in a few minutes. Want to go further? Open any clip in the **Studio**, a full
timeline editor, add titles, images, music and your own fonts, and export.

Everything runs locally; only short text prompts go to the AI model you choose (or nothing at all in **Private** mode).

<sub>Right: a clip exported from the Studio, with captions, hook headline, logo, text layers, a sticker and a music bed.</sub>

<br clear="right" />

![Ranked clips with scores, hooks and reasons](docs/screenshots/results.png)

## Quick start

Requirements: macOS (Apple Silicon recommended), Python 3.12, Node.js 20+, pnpm and FFmpeg with libass.
Linux should work too (it falls back to faster-whisper) but is less tested.

```bash
git clone https://github.com/Traianosv/AIClipMaker.git
cd AIClipMaker

brew install ffmpeg-full python@3.12 pnpm node     # macOS; ffmpeg-full includes libass for captions
python3.12 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
pnpm --dir frontend install

./run.sh                                            # API on :8000, app on http://localhost:3000
```

Open **http://localhost:3000**, go to **Settings → API keys** and paste at least one key:

| Key | Get it | Used for |
|---|---|---|
| Google Gemini (free, recommended) | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | Scoring and ranking moments, narrator voices |
| OpenRouter (free models) | [openrouter.ai/settings/keys](https://openrouter.ai/settings/keys) | Backup scoring, translation |
| Groq (optional, free tier) | [console.groq.com/keys](https://console.groq.com/keys) | Cloud transcription with Whisper (optional) |
| Pexels (optional, free) | [pexels.com/api](https://www.pexels.com/api/) | Stock videos for automatic B-roll and for videos from a script |

Keys are written to `.env` in the project folder (git-ignored, owner-only permissions) and take effect immediately.
The app never sends a stored key back to the browser. You can also copy `.env.example` to `.env` and edit it.

> The first transcription downloads the speech model (0.9 GB for Cohere Transcribe 2 Nano, the default). Later runs start in seconds.
> Pick another engine in **Settings → API keys → Transcription**.

## Features

**📥 Any source**
- Upload a file, point to one on your disk, or paste a YouTube link
- **[Channels](#channels-clips-without-a-click)**: follow YouTube, Twitch and Kick channels; every new video becomes clips by itself
- **[Live streams](#live-streams)**: clips are made while the stream is still on
- **[No video at all](#videos-from-a-script)**: write a script and get a narrated video with stock footage

**🔎 Finding the best moments**
- Transcribes locally with [Cohere Transcribe 2](https://huggingface.co/CohereLabs/cohere-transcribe-2.0) (open weights):
  more accurate than Whisper, especially in Greek, and many times faster on a Mac. Whisper (local) and Groq (cloud) remain as options
- An AI "director" scores every candidate on hook, clarity, payoff, emotion, pacing, value, loop and visual
  (weighted 0–100), explains *why*, flags risks, and re-cuts the start and end on word boundaries
- **Gaming / stream mode**: a "hype" curve from loudness spikes, on-screen action, live-chat bursts and shouted
  reactions finds the plays worth clipping, even in 6-hour streams
- **Most replayed**: for YouTube links, the parts viewers went back to most always reach the AI director, which still has to
  find them good enough (new and small videos have no such data)
- Topic search ("find moments about pricing"), clip length presets, 3 / 5 / 10 clips
- English and Greek, including translated captions

**📐 Framing that follows the story**
- Follows the active speaker in podcasts and interviews
- **[Reaction videos](#reaction-videos)**: shows the screen while the creator watches, and their face when they talk
- **Stream layout**: facecam on top, gameplay below, or draw the boxes yourself in the Studio

**🎞️ Studio: a timeline editor**
- Multi-track timeline with filmstrip thumbnails, audio waveforms, a caption track, snapping, zoom and undo/redo
- Split, trim, delete, duplicate and **reorder** pieces of the clip; change **speed** per piece (0.25× to 4×)
- **Text layers** with presets (title, label, callout, neon…): font, size, colour, outline, shadow, background box,
  alignment, rotation and opacity, dragged and resized right on the video
- **Images and stickers** (PNG, JPG, WebP, GIF) and **music or sound effects** with volume and fade in/out
- **[Automatic B-roll](#automatic-b-roll)** from Pexels, and your own video clips as layers
- **Your own fonts**: upload TTF / OTF and use them everywhere, in the preview and burned into the export
- **Stream layouts by hand**: when the webcam is guessed wrong, pick a template (cam on top, cam below, picture in
  picture, gameplay only, cam only) and drag the Facecam and Gameplay boxes on the original picture. The facecam gets
  its own timeline row, so it can show for only part of the clip
- What you see is what you export: the same FFmpeg renderer draws the final video

**✏️ Quick edit**
- Live 9:16 preview that matches the export frame for frame
- Captions and the headline keep clear of the speaker's face by themselves, and you can drag and resize both; caption styles, colours, outline or box, word-by-word highlight
- Colour grade: brightness, contrast, saturation, warmth, tint, sharpen, vignette and one-click looks
- Transcript editing: cut words, fix typos, trim start and end, remove silences and filler words, punch-ins

**🚀 Shipping**
- Export MP4 or MOV up to 4K, loudness-normalised (-14 LUFS), with SRT/ASS captions, cover image, titles,
  hashtags and platform-ready descriptions
- Select several clips and download them as **one ZIP**
- **Brand presets**: your logo, caption look and colour grade, applied in one click or to every new project
- **[Approve and schedule](#posting-approve-schedule-measure)**: clips wait for your OK, then go to YouTube Shorts, TikTok (as a draft)
  and Instagram Reels at the times you set, with your own developer apps
- **Results**: views, likes and comments next to each clip's AI score, and which lengths, styles and hours work for you
- **MCP server**: drive it from Claude Code, Claude Desktop, Cursor or any MCP client ("make 5 clips from this video")

## Videos from a script

No footage? Choose **Video from a script** on the home page, paste what the video should say (English or Greek, up to about
3 minutes) and press **Make the video**.

![Video from a script: topic box, script, narrator voices, caption style, voice speed and music](docs/screenshots/script.png)

In a minute or two you have a vertical video with:

- a **narrator**: 8 Google Gemini voices, or your Mac's own voice, which is made on your computer
- **stock footage** from Pexels for every sentence, picked by the AI from the meaning of the whole script
- **captions** timed to each spoken word, a headline, a title and hashtags, and your music if you want some

No script yet? Type a topic and let the AI write a first version for you to edit. Read it before you use it: AI can get facts wrong.
Don't like a picture? Under **Scenes**, get another one or type what you want to see. The result is a normal clip:
open it in the Studio, export it or schedule it.

![The finished video next to its scenes, each with its text, search words and an Another video button](docs/screenshots/script-scenes.png)

It needs a free Pexels key, one AI key (Gemini or OpenRouter), and Gemini for its voices.
The idea comes from [MoneyPrinterTurbo](https://github.com/harry0703/MoneyPrinterTurbo); the code here is our own.

## Channels: clips without a click

Open **Channels**, paste the link of a YouTube, Twitch or Kick channel and choose what you want from every new video:
3, 5 or 10 clips, length, language and caption style. That's it.

![Channels page: three followed channels, one with a video being processed and one live](docs/screenshots/channels.png)

- Each channel is checked about every 5 minutes. A new video is downloaded, analysed and cut without you touching anything
- Old videos are left alone when you add a channel; you can ask for the newest one right away
- A fresh upload waits for its HD version (up to 40 minutes), and a failed download is tried again later
- Turn on **Also watch live streams** to get clips while the channel is still on air
- New videos wait when less than 6 GB of disk space is free

> **It runs on your computer, not in a cloud.** Channels are checked only while the app is running and the computer is awake.
> On a Mac, **Keep this computer awake** stops it from going to sleep by itself.
> Following many channels uses more of your AI provider's free quota; when a model runs out, the app moves on to the next one.

### Live streams

Paste the link of a stream that is on right now (**New project → Live stream**). The app goes through what was streamed so
far (up to 6 hours), keeps watching, and adds clips about every 10 minutes until you press Stop or the stream ends.
Needs about 2–3 GB of disk space per hour at 1080p.

![A live stream being watched, with the clips made so far](docs/screenshots/live.png)

### Reaction videos

When a creator with a facecam watches something, a plain crop shows only their face and nobody knows what they are looking at.
The app finds the webcam box in the recording and switches between the two:

![Illustration: the recording, then the screen above the facecam while watching, then the full face while talking](docs/screenshots/reaction.png)

It works by itself for videos with a webcam in a fixed place. Videos without one keep the ordinary framing.

## Studio: a video editor built in

Click **Edit** on any clip to open the Studio.

![The Studio: library on the left, live preview in the middle, inspector on the right, multi-track timeline below](docs/screenshots/studio.png)

| Where | What you can do |
|---|---|
| **Library** (left) | Add text from presets, upload images, music and fonts (or drag files onto the window); **Layout** reframes streams |
| **Preview** (middle) | Drag layers to move them, drag the corner to resize, the dot to rotate; centre guides snap |
| **Inspector** (right) | Every setting of the selected text, image, sound, video piece or caption track |
| **Timeline** (bottom) | Drag blocks to move them in time, drag edges to trim, drag video pieces to reorder |

| Shortcut | Action |
|---|---|
| `Space` | Play / pause |
| `S` | Split at the playhead |
| `Delete` | Delete the selection |
| `⌘D` | Duplicate |
| `⌘Z` / `⇧⌘Z` | Undo / redo |
| `←` `→` (with `⇧`) | One frame (one second) |
| `⌘` + scroll | Zoom the timeline |

Edits save automatically. Uploaded images, sounds and fonts are kept in `data/assets` and `data/fonts` and can be
reused in every project. **Quick edit** is still there for fast caption and colour tweaks.

### Automatic B-roll

Turn on **Add B-roll** for a new project or a channel, or press **Find B-roll** in the Studio's Media tab. The AI picks the
moments that talk about something you can see, and the app covers them with short, silent stock videos from
[Pexels](https://www.pexels.com). Each one is an ordinary layer under the captions: move, trim or delete it.

- Needs a free Pexels API key. Only the search words are sent to Pexels
- The first 3 seconds always stay on the speaker, and B-roll covers at most 40% of a clip
- For talking videos only: streams and reaction videos are skipped, and it is off in **Private** mode

## Screenshots

| Quick edit | Processing |
|---|---|
| ![Quick edit](docs/screenshots/editor.png) | ![Live progress](docs/screenshots/progress.png) |
| **New project** | **API keys** |
| ![New project](docs/screenshots/new-project.png) | ![Settings: API keys](docs/screenshots/settings.png) |
| **Brand presets** | **AI assistants (MCP)** |
| ![Brand presets](docs/screenshots/brands.png) | ![Settings: AI assistants](docs/screenshots/assistants.png) |

<sub>The script example uses real stock footage from Pexels, credited in the picture. The other demo footage is a synthetic video made for this README (text-to-speech voice over animated gradients); the music bed and sticker were generated for it too.
The channels, the live stream, the posted clips and all view counts are made-up examples shown in the real app, and the reaction picture is a drawing.</sub>

## Transcription engines

Pick one in **Settings → API keys → Transcription**. Measured on an Apple M4 MacBook Air (16 GB):

| Engine | 9-min English file | Speed | Greek errors (FLEURS)¹ | English errors (Open ASR)¹ | Download |
|---|---|---|---|---|---|
| **Cohere Transcribe 2 Nano** (default) | **7 s** | ~80× real time | 7.4% | 5.8% | 0.9 GB |
| Cohere Transcribe 2 | 21 s | ~27× real time | **4.1%** | **5.0%** | 4.3 GB |
| Whisper large-v3 (local, MLX) | 192 s | ~3× real time | 11.1% | 8.2% | 3 GB |
| Groq (cloud Whisper) | depends on upload | | 11.1% | 8.2% | none |

¹ Word error rates published on the [Cohere Transcribe 2 model card](https://huggingface.co/CohereLabs/cohere-transcribe-2.0); lower is better.
All local engines give word-level timestamps for captions. **Making Greek content? Choose Cohere Transcribe 2**: it gets
homophones like «ναι» / «νε» right where Nano sometimes doesn't.

## How it works

```
video ─► probe + audio ─► transcribe (Cohere) ──► candidate windows ─► AI pre-filter ─► AI director scoring
                                    │                                                         │
              gaming: hype curve (loudness, motion, chat, reactions)              re-cut on word boundaries
                                                                                              │
       posting kit ◄─ final render (FFmpeg + libass) ◄─ your edits (Studio / quick edit) ◄─ ranked clips + previews
```

- **Backend**: FastAPI + SQLite, a resumable job queue, FFmpeg (VideoToolbox on macOS) for previews and renders
- **Channels**: one background thread lists the newest videos of each channel with [yt-dlp](https://github.com/yt-dlp/yt-dlp) and puts new ones in the same queue
- **Reaction framing**: OpenCV finds the facecam box from faces and still edges across the video, then plans each shot
- **Frontend**: Next.js 16, React 19, Tailwind CSS 4; the player draws captions and grade live so edits are instant
- **Models**: every model ID and fallback chain lives in [`backend/config/models.yaml`](backend/config/models.yaml)

## Use it from an AI assistant (MCP)

AI Clip Maker ships an [MCP](https://modelcontextprotocol.io) server, so assistants like Claude Code, Claude Desktop or
Cursor can make and export clips for you. Keep the app running (`./run.sh`), then register the server.
The easiest way: open **Settings → AI assistants**. It shows these commands filled in with your own paths, with Copy
buttons and a **Test** button.

**Claude Code**

```bash
claude mcp add ai-clip-maker -- /path/to/ai-clip-maker/.venv/bin/python /path/to/ai-clip-maker/backend/app/mcp_server.py
```

**Claude Desktop, Cursor and others** (`mcpServers` in the client's config file)

```json
{
  "mcpServers": {
    "ai-clip-maker": {
      "command": "/path/to/ai-clip-maker/.venv/bin/python",
      "args": ["/path/to/ai-clip-maker/backend/app/mcp_server.py"]
    }
  }
}
```

Then ask, for example: *"Make 5 punchy clips from ~/Videos/episode12.mp4, wait until they're ready and export the top 3."*

| Tool | What it does |
|---|---|
| `make_clips` | Start a project from a local video or YouTube link (asks you to confirm you own the video) |
| `make_video_from_script` | Turn a script into a narrated video with stock footage |
| `project_status` | Progress; can wait for the project to finish |
| `list_projects` | Recent projects |
| `list_clips` | Ranked clips with score, title, hook, why it works, risks and hashtags |
| `clip_transcript` | What is said in a clip |
| `export_clips` | Render clips and save each MP4 with its posting kit to a folder |

Posting to social media is deliberately not available to assistants: publishing stays a click in the app.
If the API is not on `localhost:8000`, set `CLIPMAKER_API_URL` in the server's environment.

## Brands

**Settings → Brands**: upload a logo (PNG with transparency works best) and pick a caption style. In the editor's
**Brand** tab, apply it to a clip, drag the logo where you want it, or save a clip's look as a new brand.
Mark a brand as default to apply it to every new project.

## Posting: approve, schedule, measure

Open **Posts**. New clips from your channels wait under **To approve**, and you can add clips from any project.
Check the title and caption, choose where it goes and press **Approve**.
Nothing is posted without your approval.

![Posts page: a clip waiting for approval with its title, caption, platforms and time](docs/screenshots/posts.png)

- Approved clips take the next free time of your weekly plan (for example every day at 12:00 and 18:00), or a time you pick
- The clip is exported by itself before its time, and you can change or cancel it until then
- The app must be running and the computer awake at posting time. For YouTube you can choose to upload early; YouTube then
  publishes the clip at the right time even if your computer is off
- If a time is missed by more than 3 hours, the clip is not posted late: the app asks you what to do

**Results** shows how published clips are doing. After 5 clips that are at least 2 days old, it compares lengths, scores,
caption styles and hours with your own typical clip, and lengths that work for you move up in the approval list.

![Results page: total views over time and which lengths, scores, styles and hours work best](docs/screenshots/analytics.png)

### Connect your accounts

Each platform needs a free developer app of your own. Paste its credentials in **Settings → Posting accounts**
and press **Connect**. The redirect URI to register is shown in
the app (`http://localhost:8000/v1/social/<platform>/callback`).

| Platform | What you need | Good to know |
|---|---|---|
| YouTube Shorts | Google Cloud project with *YouTube Data API v3* and an OAuth client (Web application) | Public, unlisted or private. Google's daily API quota limits how many videos you can upload |
| TikTok | TikTok developer app (Desktop) with Login Kit and Content Posting API (`video.upload`) | Clips land as **drafts in your TikTok inbox**; add a sound and post in the app. TikTok gives no view counts for drafts |
| Instagram Reels | Professional account, long-lived token with `instagram_content_publish`, your IG user ID | Beta: uploaded from your computer with Meta's resumable upload |

Sign-in tokens are stored in `data/social.json` with owner-only permissions.

## Project layout

```
backend/
  app/main.py              REST API
  app/pipeline/            media, asr, hype, analysis, captions, react (reaction framing), render, download, live, runner
  app/channels.py          followed channels: finds new videos and starts projects
  app/posts.py             approval queue, weekly plan, scheduled posting  ·  stats.py (views, comparisons)
  app/script.py            videos from a script  ·  voice.py (narrator, word times)
  app/broll.py             automatic B-roll from Pexels  ·  exports.py (export queue)
  app/keys.py              API keys (Settings page)  ·  brands.py  ·  social.py (posting)
  app/mcp_server.py        MCP server for AI assistants
  app/studio.py            Studio: timeline doc, uploaded images / sounds / fonts
  config/models.yaml       model IDs and fallback chains
  tests/                   pytest
frontend/
  components/              NewProject, ScriptForm, Scenes, Channels, JobView, LivePanel, Editor (quick edit), Player, Settings, Posts, Results
  components/studio/       Studio editor: stage, timeline, panels
  lib/                     API client, colour grade, EN/EL strings
docs/screenshots/          README images
data/                      your projects (git-ignored)
```

## Tests

```bash
cd backend && ../.venv/bin/python -m pytest -q
cd frontend && npx tsc --noEmit
```

## Security and responsible use

- The API has no login. It is meant to run on your own computer and listens on `localhost` only; don't expose
  ports 8000 or 3000 to a network.
- Only clip videos you own or have permission to use. The app asks you to confirm this for every project
  and every channel you follow.
  Game footage, music and other people's streams may be covered by copyright and platform rules.

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
