# Kosh Bank AI Card Advisor: a real-time voice agent that sells credit cards

A live, multilingual voice agent for a fictional Indian bank, **Kosh Bank**. Open the web page, press **Start call** and talk to *Simran* (or *Shubh*) in English, Hindi, Hinglish or nine other Indian languages. The agent:

- **pitches a card** that fits the caller's spending and profile, with an estimate of the yearly value in rupees;
- **explains** features, fees, rewards and eligibility, using exact figures from the product catalog;
- **handles objections** (fees, "I already have a card", debt worries, "is this a bot?");
- **captures interest**: starts an application or books a callback with a human, after reading the details back and getting explicit consent;
- **answers FAQs** from a knowledge base of 49 FAQ entries on the bank's card products and policies, plus a summary of each card.

You can interrupt it at any time, the way you would interrupt a person.

**Live demo:** https://kosh-voice-agent.onrender.com (free hosting, so the first visit after 15 idle minutes takes about a minute to load) · **Architecture note:** [/architecture](https://kosh-voice-agent.onrender.com/architecture) on the live app, or as a PDF: [docs/Kosh-Bank-architecture-note.pdf](docs/Kosh-Bank-architecture-note.pdf) (one slide: how a call works and which model does what)

> Kosh Bank, its cards and its policies are fictional, written for this demo in the style of Indian card products. Please use dummy details when trying it.

---

## The web app

- **Call stage.** A voice orb that moves with the caller's voice and Simran's, a status line (listening, hearing you, thinking, speaking), the call timer against the six-minute limit, mute, and a choice of language (auto-detect or one of 11) and voice (Simran or Shubh).
- **Live transcript.** The sentence being spoken is highlighted; anything cut off by an interruption is struck through. Tool steps appear in line (cards compared, eligibility checked, FAQ searched), and every application or callback shows its reference number. Each reply shows its response time split by model (speech-to-text, LLM, voice). Suggestion chips and a text box let callers type instead of speaking.
- **Insights.** The best-fit card with its estimated yearly value split into rewards, perks and fee, the reasons it fits and the runners-up; the eligibility result; applications and callbacks with masked phone numbers; and the card catalogue (tap a card to ask about it).
- **After the call.** A summary of the recommendation, any reference numbers and the median response time, with a one-tap new call.
- **Conversation history.** Finished calls and chats are saved in the caller's browser and listed on the start page, newest first, with their best-fit card and any callback or application. Open one to read it again with the insights it ended with; **Back** returns to the start page.
- **Everywhere.** Works on phones (the stage shrinks to a call bar during a call), follows the system's light or dark mode, can be used from the keyboard and respects reduced-motion settings.

### Self-serve pages (no voice needed)

The same site has pages for people who would rather read and click. They share the top menu with the voice page, which stays the home page (`/`) and comes first in the menu.

- **Cards** (`/cards`): all seven cards with filters (lifetime free, cashback, travel, premium, first card, business) and a table comparing every fee, reward and eligibility rule.
- **Card details** (`/cards/<id>`): features and benefits, rewards by spend category, fees and charges (including late-payment slabs and GST), eligibility criteria and similar cards.
- **Eligibility** (`/eligibility`): a short form (how you earn, age, income, and optionally credit score and fixed deposit) that checks all seven cards and explains each result.
- **Apply** (`/apply`): starts an application and stops there. Choose a card, enter name, mobile and city, give consent, and get a reference number straight away. The rest of the journey (KYC, income checks and the credit decision) is not part of the site.
- **FAQ** (`/faq`): all 49 answers grouped by topic, with instant search and a link to each answer.

Every page has an **Ask Simran** link that opens the voice page with the question already typed; nothing starts until the visitor sends it. The voice page asks before you leave it during a call. These pages read the same catalogue, FAQ and eligibility rules as the agent and file applications into the same store, so both channels always agree. They call no model, so they use no API credit.

## Architecture

```mermaid
flowchart LR
  subgraph Browser
    MIC[Microphone] --> VAD["Silero VAD v5<br/>(onnxruntime-web)"]
    VAD -- "utterance, 16 kHz PCM" --> WSC((WebSocket))
    WSC -- "sentence text + 24 kHz PCM" --> PLAY[Web Audio playback]
    VAD -. "caller starts talking:<br/>stop audio, barge_in" .-> WSC
  end

  subgraph Server["FastAPI server (Docker on Render)"]
    WSS((WebSocket)) --> STT["Saaras v4<br/>speech-to-text"]
    STT -- transcript + language --> LLM["Sarvam-105B<br/>sarvam-105b-conversations<br/>streaming + tool calls"]
    LLM <--> TOOLS["Tools (Python)<br/>recommend_cards · check_eligibility<br/>search_knowledge_base (BM25)<br/>start_application · schedule_callback · end_call"]
    TOOLS --- DATA[("cards.json<br/>faq.md")]
    LLM -- "tokens" --> CHUNK[Sentence chunker]
    CHUNK -- "one sentence at a time" --> TTS["Bulbul v4 Flash<br/>streaming text-to-speech"]
    TTS --> WSS
  end

  WSC <--> WSS
```

### Which model does what

| Job | Model / component | Why this choice |
|---|---|---|
| Voice activity detection | **Silero VAD v5**, in the browser (onnxruntime-web) | Runs on the caller's device, so silence is never streamed and an interruption is detected in tens of milliseconds, without a server round trip. |
| Speech-to-text | **Sarvam Saaras v4** (`saaras:v4`, REST, `codemix` mode) | Built for Indian speech: 22 Indian languages plus English with automatic language detection. `codemix` keeps English words in Latin script and Hindi in Devanagari, so Hinglish arrives readable. Keyterm biasing is switched off: in live tests it inserted product names into unrelated speech, while without it "Kosh" is at worst spelled "Kosha", which the LLM absorbs. |
| Conversation and reasoning | **Sarvam-105B**, `sarvam-105b-conversations` | Indian-language-native LLM. The conversational variant has reasoning switched off and is tuned for voice agents, which keeps the time to first token low. OpenAI-compatible tool calling, and prompt caching through `x-session-affinity`. |
| Text-to-speech | **Sarvam Bulbul v4 Flash** (`bulbul:v4-flash`, HTTP streaming) | Low time to first audio, 11 Indian languages, and code-mixed personas (for example `simran_enhi_customer`) that pronounce Hinglish naturally. Numbers and currency are normalised. **Bulbul v3** is used where v4 Flash has no persona yet (Malayalam, Odia, female Tamil and Punjabi). |
| FAQ retrieval | **BM25** with synonyms, no model | The knowledge base has 56 entries (49 FAQs and 7 card summaries), so lexical search is instant, free and predictable. It can be swapped for embeddings when the corpus grows. |
| Product logic | **Plain Python rules** | Fees, eligibility and reward maths must be exact and auditable, so the LLM calls tools for every figure instead of generating it. |

### One turn, step by step

1. The browser's VAD hears the caller stop talking (0.6 s of silence) and sends the utterance as 16 kHz, 16-bit PCM in one binary WebSocket frame.
2. The server sends it to **Saaras v4**. The detected language becomes the reply language when detection is confident.
3. **Sarvam-105B** streams its answer. When it needs facts it calls tools, such as `recommend_cards` with the caller's spends or `search_knowledge_base` with an English query. Tool results go back to the model, for up to four steps per turn.
4. As soon as a sentence is complete it goes to **Bulbul v4 Flash**. Two sentences synthesise in parallel and are delivered strictly in order. Each sentence uses the voice and language that match its script, so a Hindi sentence gets a Hindi voice.
5. The browser schedules the 24 kHz PCM gaplessly with Web Audio and highlights the sentence being spoken.

**Interrupting (barge-in).** While the agent talks, the VAD keeps listening with a stricter threshold, so speaker echo does not trigger it. Real speech stops playback at once on the device. The browser then tells the server which sentence the caller had heard. The server cancels generation and keeps only the heard part in the conversation history, so the agent never thinks it said something the caller did not hear. If the caller pauses mid-thought and carries on ("I want a card … for travel"), the words are merged and answered together.

### Latency

| Stage | Typical time |
|---|---|
| End of speech detected (VAD silence window) | 0.6 s |
| Saaras v4 speech-to-text | 0.56 s |
| Sarvam-105B first token | 0.18 s |
| First sentence complete, then Bulbul first audio | 0.23 s (0.7 s when the model calls a tool first) |
| Network: the caller's audio up, the first reply audio down | 0.3 s |
| **Caller stops talking → agent starts talking** | **about 2.2 s** (2.0 s without a tool call, 2.3 s with one) |

Medians of 12 replies in two scripted calls to the live app (`tests/sim_call.py`, 18 December 2026). The 0.6 s is a setting, not a measurement, and the network time depends on the caller's connection.

The app shows this split under every reply.

### Running cost

Everything except the Sarvam APIs is free: open-source libraries, the in-browser VAD model and a free Render web service. Sarvam bills per use. Rates are Sarvam's pay-as-you-go prices in December 2026; the per-minute figures are estimates.

| Item | Rate | Per minute of conversation |
|---|---|---|
| Bulbul v4 Flash (TTS) | ₹2 per 1,000 characters | ≈ ₹1.20 (about 600 characters spoken by the agent) |
| Saaras v4 (STT) | ₹0.49 per audio minute | ≈ ₹0.20 (the caller talks about 40% of the time) |
| Sarvam-105B (LLM) | ₹10 / ₹25 per 1M input / output tokens (introductory) | ≈ ₹0.15 (about 4 turns of 3-5K tokens) |
| Hosting, VAD, libraries | Free | ₹0 |
| **Total** | | **≈ ₹1.5 a minute** |

New Sarvam accounts get ₹100 of credit, which covers about an hour of calls. The default limits cap total talk time at 40 minutes a day, so a public link cannot use up the credit in a single day. When the credit runs out, Sarvam refuses further requests with HTTP 402 and nothing is billed.

---

## Conversation design and guardrails

- **Grounded figures only.** The system prompt carries a summary of all seven cards, and tools return exact fees, reward maths and FAQ answers. If the FAQ has no answer, the agent says a specialist will confirm and offers a callback instead of guessing.
- **Consultative selling.** The agent discovers needs first (main spends, monthly spend, income and employment, travel, fee sensitivity), then recommends one card with a value estimate built on stated assumptions. It handles objections with facts, such as fee waivers, net value after the fee, or a lifetime-free alternative.
- **Consent before capture.** It collects name, mobile and city (or a callback slot), reads them back, and submits only after an explicit yes. Every capture gets a reference number. It will not start an application for a card the caller clearly does not qualify for, because that would cost them a hard credit enquiry; it suggests one they do qualify for.
- **Indian rules reflected in the demo.** It introduces itself as an AI advisor in its first sentence, confirms it whenever asked, and offers a human callback. Callbacks are only offered between 10:00 and 19:00 IST, in line with RBI's calling-hours rule for card sales. It never asks for OTPs, PAN, Aadhaar, CVV or card numbers, and never promises approval.
- **Language.** It replies in the caller's language and script. Hinglish is written in Devanagari with English banking terms in Latin script, which is how Bulbul's code-mixed voices read best.

## Privacy and public-demo safeguards

- The call panel says Simran never asks for OTPs, PAN, Aadhaar or card numbers, and she never does. If a caller seems to share real personal details, she reminds them that dummy details are fine.
- Saved conversations stay in the caller's own browser (`localStorage`, the last 20), with phone numbers masked before saving. **Clear all** deletes them. Nothing is stored on the server.
- Captured applications and callbacks are kept **in memory only** (capped at 200, cleared on restart). The phone number is masked in the UI, and there is no database. This includes applications from the Apply page, which accepts at most 5 per visitor per hour and 100 a day.
- The eligibility form's answers stay in the browser tab (`sessionStorage`) only to fill the form in again if you come back to it, and are gone when the tab closes. The Apply page asks only for name, mobile and city, and never for OTPs, PINs, CVVs, PAN, Aadhaar or card numbers.
- Transcripts are not logged unless `LOG_TRANSCRIPTS=1` is set.
- Cost and abuse limits: at most 2 concurrent calls, 5 calls per IP per hour, 25 calls and 40 minutes of talk time per day, 6 minutes and 60 turns per call, and 29 s per utterance. The per-IP limits use the caller's address as reported by Cloudflare, which sits in front of Render, so a caller cannot get around them by sending made-up IP headers.
- The API key lives only in the server's environment (an environment variable set in the Render dashboard). It never reaches the browser or the repository.

## Run it locally

Requires Python 3.12 or newer (the Docker image uses 3.12; the offline tests also pass on 3.15) and a Sarvam API key from [dashboard.sarvam.ai](https://dashboard.sarvam.ai).

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
# Prompt for the key without echoing it, so it stays out of the shell history:
$env:SARVAM_API_KEY = [System.Net.NetworkCredential]::new("", (Read-Host "Sarvam API key" -AsSecureString)).Password
.venv\Scripts\python -m uvicorn app.main:app --port 7860
```

Then open http://localhost:7860. Microphone access works on `localhost` and on HTTPS.

**Review mode** (leave notes on the page while you try it)

```powershell
$env:REVIEW_NOTES = "1"
.venv\Scripts\python -m uvicorn app.main:app --port 7860
```

Open http://localhost:7860/?review=1. Press **Add note** (or N), click any part of the page and type; each note gets a numbered pin. The page works as usual between notes, so you can start a call or switch tabs first. **Save for Claude** writes every note, with the element, screen size and call state it was left on, to `review/notes.md` (and `review/notes.json`). The folder is git-ignored and never deployed. The server accepts notes only when `REVIEW_NOTES=1` is set and only from pages opened on this computer; without it, `?review=1` does nothing.

**Tests**

```powershell
.venv\Scripts\python -m unittest discover -s tests -v   # offline: catalog, FAQ search, tools, call loop with fakes
.venv\Scripts\python tests\text_chat.py                # live, text only: LLM + tools on scripted conversations
.venv\Scripts\python tests\sim_call.py                 # live, full voice loop with a synthetic caller; prints latency
```

**Deploy to Render** (free web service, no card)

The repository includes a Render Blueprint, `render.yaml`: one free Docker web service in Render's Singapore region, the closest to Sarvam AI's servers in India. In the Render dashboard choose **New > Blueprint**, pick this repository and paste the Sarvam key when Render asks for `SARVAM_API_KEY`. Render builds the Dockerfile and redeploys on every push. A free service sleeps after 15 minutes without traffic and takes about a minute to wake.

**Or deploy to Hugging Face Spaces.** Since 2026, Docker Spaces on the free CPU tier need a PRO subscription.

```powershell
$env:HF_TOKEN = [System.Net.NetworkCredential]::new("", (Read-Host "Hugging Face write token" -AsSecureString)).Password
.venv\Scripts\python deploy\deploy_hf.py
```

The script creates the Space, stores `SARVAM_API_KEY` as a Space secret and uploads the code.

**Configuration** (environment variables): `SARVAM_API_KEY` (required); `LLM_MODEL`, `TTS_MODEL`, `STT_MODEL` and `TTS_PACE` to swap models or pacing; `LLM_BASE_URL` and `LLM_API_KEY` for any OpenAI-compatible LLM; the limits `MAX_CONCURRENT_SESSIONS`, `MAX_SESSION_SECONDS`, `MAX_SESSIONS_PER_IP_PER_HOUR`, `MAX_SESSIONS_PER_DAY`, `MAX_CALL_MINUTES_PER_DAY`, `MAX_APPLICATIONS_PER_IP_PER_HOUR` and `MAX_APPLICATIONS_PER_DAY`; `CLIENT_IP_HEADER` and `TRUSTED_PROXY_HOPS`, which tell the limits where to find the caller's IP behind proxies other than Render's; and `ADMIN_KEY`, which enables `/api/leads?key=…` (masked leads); `REVIEW_NOTES=1` for local review mode.

## Project layout

```
app/
  main.py        FastAPI app: pages, WebSocket /ws, /api/cards, /api/health, admin /api/leads, demo limits
  selfserve.py   self-serve pages: /api/catalog, /api/faq, /api/eligibility, /api/applications (no model calls)
  session.py     one call: STT -> LLM with tools -> sentence chunker -> streaming TTS; barge-in handling
  sarvam.py      Saaras v4, Bulbul v4 Flash (streaming) and Sarvam-105B (streaming, tools) clients
  agent.py       persona, system prompt, tool schemas and execution, greetings, voices per language
  catalog.py     card catalog, eligibility rules, recommendation and value maths
  knowledge.py   BM25 search over the FAQ and per-card fact sheets
  text_utils.py  sentence chunking, script-based language detection, phone validation and masking
  leads.py       in-memory store for applications and callbacks
  review.py      local review mode: saves notes left on the page to review/notes.md
data/
  cards.json     7 fictional cards: fees, rewards, perks, eligibility
  faq.md         49 FAQ entries: fees, rewards, eligibility, application, usage, security
static/          voice page (VAD, WebSocket, Web Audio playback, live insights, saved conversations), self-serve pages
                 (site.html, site.js), shared top menu (nav.js), the architecture note, review overlay
tests/           offline unit tests, call-loop tests with fakes, live text and voice test scripts
deploy/          Hugging Face Spaces deploy script
docs/            the architecture note as a PDF
render.yaml      Render Blueprint: one free web service built from the Dockerfile
```

## What I would build next

- **Lower latency:** Saaras streaming speech-to-text over WebSocket (the transcript is ready when the caller stops), the Bulbul WebSocket for text-to-speech, and starting the LLM on a confident partial transcript.
- **Telephony and scale:** run the same agent on phone lines through Sarvam Samvaad or Exotel/Twilio. Add campaign dialling within calling hours and DND scrubbing.
- **Bank integration:** CRM and loan-origination APIs instead of the in-memory store, pre-approved offers by customer, and DPDP-compliant consent records.
- **Quality:** an evaluation set of simulated callers (personas × languages × objections) scored by an LLM judge for accuracy, compliance and conversion. Add call analytics on objections and drop-off points.

---

Built with Sarvam AI's APIs, FastAPI, @ricky0123/vad-web and onnxruntime-web.
