# J.A.R.V.I.S. Interview Preparation

This guide is based on the current project code. It covers the architecture, request flow, tool dispatch, provider fallback, and memory design, plus concise answers to likely interview questions.

## 30-second project introduction

> J.A.R.V.I.S. is a Python desktop assistant that accepts voice or typed commands, asks an LLM to respond or produce a structured action tag, and dispatches that action through a central tool registry. It supports multiple LLM providers in a fallback sequence, uses ChromaDB for persistent conversation recall and preferences, and can operate desktop features such as system commands, file writing, project scaffolding, news, weather, and media hotkeys. The interface supports voice, typed-with-audio, and text-only modes.

## High-level architecture

```text
main.py
  ├─ Selects Voice, Night, or Silent mode
  ├─ Gets speech input (audio_engine.listen) or typed input
  └─ Sends each request to core.action.performAction
       ├─ Builds recent in-memory chat context
       ├─ Calls brains.llm_brain.askJarvis
       │    ├─ Gemini Flash
       │    ├─ Mistral Small
       │    ├─ Gemini Flash-Lite
       │    └─ OpenRouter
       │         Each provider builds a system prompt using
       │         config.system_instruction.getSystemPrompt
       │           ├─ Recent conversation context
       │           ├─ ChromaDB conversation recall
       │           └─ ChromaDB preferences
       ├─ Extracts an optional [ACTION: ...] tag
       ├─ Speaks/displays the conversational response
       └─ Resolves the action name in core.registry.TOOL_REGISTRY
            └─ Executes the mapped function in tools/
                 └─ Prints the result and speaks successful results

Persistent storage: ChromaDB under .jarvis_memory/
Voice output: Kokoro TTS; uses CUDA when available, otherwise CPU
```

### Main components

| Component | Responsibility |
|---|---|
| `main.py` | Startup, interaction-mode choice, input loop, and exit handling. |
| `core/audio_engine.py` | Speech recognition input and Kokoro text-to-speech output. |
| `core/action.py` | Coordinates an LLM turn, keeps the short-term context window, extracts action tags, dispatches tools, and saves conversational exchanges. |
| `core/registry.py` | Maps action names to their Python implementations. |
| `brains/llm_brain.py` | Tries configured model calls in sequence and returns the first non-empty answer. |
| `brains/llm_gemini.py`, `brains/llm_mistral.py`, `brains/llm_openRouter.py` | Provider-specific API adapters. |
| `config/system_instruction.py` | Builds the prompt with live date/time, defaults, recalled memory, preferences, recent context, and action instructions. |
| `memory/memory_chroma.py` | Creates/uses persistent ChromaDB collections for conversations and preferences. |
| `tools/` | Implements system, file, development, weather, preference, media, and news operations. |

## What happens for one request?

1. `main.py` reads a voice command or a typed command, depending on the selected mode.
2. `performAction` joins the recent in-process conversation entries and passes them with the current request to `askJarvis`.
3. The selected provider builds a system prompt. It includes the current date/time, defaults for OS/browser/location, relevant long-term memories, all stored preferences, and the short-term chat context.
4. The model returns conversational text and, only when it should take an action, a final tag such as `[ACTION: SYSTEM_STATUS]` or `[ACTION: GET_SEARCH_NEWS | AI safety]`.
5. `performAction` extracts the tag with a regular expression. It separates the action name and arguments on `|`, looks up the action in `TOOL_REGISTRY`, and calls the mapped function with those arguments.
6. The natural-language portion is displayed or spoken. Tool output is printed; successful tool output is also spoken when audio is enabled.
7. When there is conversational text, it is added to the recent context and stored in the long-term conversation collection.

The model does not directly invoke Python functions through a provider's native function-calling API. It emits a text action tag, and the application parses and dispatches it.

## Tool dispatch and registry

`TOOL_REGISTRY` in `core/registry.py` is a dictionary from an action string to a function. `performAction` parses the action string, finds the function, and calls it with the arguments from the tag. Tool functions generally return `(success, message)`; the dispatcher uses these values to print the result and decide whether to speak it.

`SPEAK_RESULT_ACTIONS` is built from the registry keys at runtime. Since every successfully dispatched action is in that set, successful action messages are eligible for speech in non-silent modes.

### Registered actions

| Category | Action tags | What they do |
|---|---|---|
| System | `CMD` | Runs a shell command through `subprocess.Popen`; some development-related commands open a separate console. |
| System | `SYSTEM_STATUS` | Reports CPU utilization, RAM utilization, and available RAM using `psutil`. |
| Files | `WRITE_FILE` | Writes supplied content to a named file as UTF-8. |
| Project scaffolding | `REACT_APP` | Starts a Vite React project scaffold. |
| Project scaffolding | `NEXT_APP` | Starts a Next.js project scaffold. |
| Project scaffolding | `FLUTTER_APP` | Starts a Flutter project scaffold. |
| Project scaffolding | `REACT_NATIVE_APP` | Starts a React Native project scaffold. |
| Project scaffolding | `DJANGO_APP` | Starts a Django project scaffold. |
| Web | `GET_WEATHER` | Looks up a city and requests current weather from OpenWeatherMap; needs `OPENWEATHER_API_KEY`. |
| Preferences | `SAVE_PREFERENCE` | Saves/updates a preference by key in ChromaDB. |
| Preferences | `DELETE_PREFERENCE` | Deletes a preference by key from ChromaDB. |
| Media | `PAUSE_RESUME` | Sends a play/pause media hotkey using `pyautogui`. |
| Media | `VOLUME_DOWN`, `VOLUME_UP` | Sends five volume-down or volume-up hotkeys. |
| Media | `PLAY_NEXT`, `PLAY_PREVIOUS` | Sends next-track or previous-track hotkeys. |
| News | `GET_TOP_HEADLINES` | Fetches top Google News headlines. |
| News | `GET_TOPIC_NEWS` | Fetches headlines for a topic, with search as a fallback for an unrecognized topic. |
| News | `GET_GEO_NEWS` | Tries localized headlines for a mapped country, then falls back to searching for news about the location. |
| News | `GET_SEARCH_NEWS` | Searches Google News for a free-text query. |

The system prompt also describes browser/search actions using `CMD` (for example, opening a URL or a search-results page); those are not separate registry entries.

### Extending the registry

To add a tool, implement a function in `tools/`, import it in `core/registry.py`, and add an action-name-to-function entry in `TOOL_REGISTRY`. The model must also be given instructions for when and how to emit that tag in `config/system_instruction.py`. The dispatcher itself is generic, so it does not need a new action-specific branch.

## LLM fallback providers

The sequence in `brains/llm_brain.py` is:

1. Gemini `gemini-3.5-flash`
2. Mistral `mistral-small-latest`
3. Gemini `gemini-3.5-flash-lite`
4. OpenRouter `minimax/minimax-m2`

The chain returns as soon as a provider returns a non-empty answer. Provider exceptions are caught so the next provider can be tried. If all providers fail or return an empty result, J.A.R.V.I.S. returns a fixed server-failure response.

Each adapter asks for up to 500 output tokens. Gemini uses temperature `0.5`; Mistral and OpenRouter use `0.1`. These providers receive the same user question and a prompt assembled from current context and memory.

Implementation detail: OpenRouter catches its own exceptions and returns `None`; the outer chain then proceeds to its final failure response. Gemini and Mistral exceptions are caught by the outer chain. This is sequential failover, not parallel requests or model voting.

## Memory: short-term, long-term, and preferences

### Short-term working context

- Stored in the Python list `recent_chat_history` in `core/action.py`.
- Passed to the next model prompt to preserve the immediate conversational thread.
- It exists only in the current process; it is not restored after a restart.
- The list is trimmed when its length exceeds eight entries, retaining the last six.
- Entries are user messages and the assistant's conversational text. Tool output itself is not added to this list.

### Long-term conversation memory and semantic retrieval

- Stored in ChromaDB's `conversation_history` collection under `./.jarvis_memory`.
- When there is conversational response text, the code stores a document containing the timestamp, user query, and assistant response. The document is tagged with the metadata role `conversation`.
- Before a model call, `recall_relevant_memories` queries that collection using the current question and asks ChromaDB for the two nearest documents (`n_results=2`).
- This is semantic retrieval: it searches by query relevance rather than simply replaying the latest conversations or requiring an exact phrase match. The application supplies the query text to ChromaDB and does not explicitly configure an embedding model in this code.
- Because this collection is persistent, it is intended to survive application restarts.

### Preferences

- Stored separately in the persistent `preference` collection.
- A preference has a key, string value, and update timestamp in its metadata; its document is formatted as `key = value`.
- Saving checks for an existing item with that key and updates it; otherwise it adds a new item. Deleting and recalling preferences are separate operations.
- The system prompt includes recalled preferences on each prompt build. The greeting code also reads preferences to choose a call name (checking keys such as `callMe`, `nickname`, and `name`).
- Preferences are not the same as conversation memories: preferences represent explicit user settings, while conversation records represent past exchanges that may be retrieved as context.

### Short answer: “What is semantic retrieval?”

> The conversation is stored as documents in ChromaDB. For a new question, the application asks ChromaDB for the two documents most relevant to that query. This gives the model selected historical context without putting the entire conversation archive into every prompt.

### Short answer: “How do short- and long-term memory differ?”

> Short-term memory is a small in-memory list used to maintain continuity in the current session, and it disappears when the process ends. Long-term conversation memory and user preferences are persisted in separate ChromaDB collections, so relevant past exchanges and settings can be recalled after a restart.

## Input and voice modes

| Mode | Input | Response |
|---|---|---|
| Voice | Speech captured from the microphone and transcribed using `recognize_google` with `en-IN`. | Text-to-speech through Kokoro. |
| Night | Typed commands. | Text and audio response. |
| Silent | Typed commands. | Text only; the greeting is printed instead of spoken. |

Kokoro is initialized in `core/audio_engine.py`; the code selects CUDA when available and otherwise selects CPU. The output voice is `bm_daniel` at speed `1.15`, played at a 24 kHz sample rate.

## Strong points to discuss

- **Separation of concerns:** Provider adapters, prompt construction, dispatching, memory, and tool implementations have distinct modules.
- **Provider resilience:** A sequential multi-provider chain avoids making one LLM endpoint a single point of failure.
- **Extensible action routing:** The registry maps model-readable action names to tool functions without hardcoding every tool in the dispatch path.
- **Persistent personalization:** Preferences and conversation history live in separate ChromaDB collections.
- **Multiple interaction modes:** Voice, typed-with-audio, and text-only modes cover different environments.
- **Useful integrations:** Desktop automation, resource monitoring, project scaffolding, news, weather, and file operations are exposed through tools.

## Trade-offs and limitations worth acknowledging

- The action protocol is plain text parsed by a regular expression. It is straightforward, but malformed tags, delimiters inside arguments, or unexpected model output can make parsing brittle.
- `CMD` executes a shell command with `shell=True`. The keyword blocklist in `is_safe_command` is only a basic filter; it is not a complete command-safety boundary. A production design should use allowlisted operations, strict argument validation, and explicit user confirmation for risky actions.
- Tool functions are called with parsed string arguments, so tool signatures and the model's tag format must stay aligned.
- Short-term context, memory recall, and preference lookup are synchronous pieces of the request path; persistent retrieval only requests two conversation results.
- Speech recognition uses the Google recognition service, so microphone transcription is not entirely local. Kokoro text-to-speech runs locally.
- Secrets are read from environment variables, but startup code accesses some provider keys directly. Missing configuration can therefore cause failures during module import or provider initialization.
- The README mentions dynamic location awareness, but the code shown builds a prompt from a default location and stored preferences; actual weather/news location data is fetched only when the corresponding tool is called.

## Likely interview questions and sample answers

### “Walk me through the architecture.”

> `main.py` owns the interaction loop and input mode. `core.action` orchestrates each turn, calls the LLM layer, parses any action tag, and dispatches through `core.registry`. The provider adapters live in `brains`, prompt construction lives in `config`, ChromaDB persistence lives in `memory`, and individual operations live in `tools`. Audio input/output is isolated in `core.audio_engine`.

### “How does tool dispatch work?”

> The system prompt teaches the model a fixed action-tag format. The model returns normal text plus an optional final tag. `performAction` extracts the tag, splits its action name and pipe-separated arguments, looks up the function in `TOOL_REGISTRY`, and invokes it. The function returns a success flag and message, which the app prints and may speak.

### “Why use a tool registry?”

> It separates the model-facing action name from implementation details and keeps dispatch generic. New capabilities can be added by implementing and registering a function and documenting the tag for the model, rather than adding another special case to the dispatcher.

### “How do you handle provider outages?”

> `askJarvis` tries Gemini Flash, Mistral Small, Gemini Flash-Lite, and OpenRouter in order. It returns the first non-empty answer and catches provider failures to continue to the next option. If none produces an answer, it returns a fixed failure message.

### “How is long-term memory different from conversation history?”

> In this implementation, the short-term conversation list is a small current-process context window. Long-term conversation history is persisted and queried semantically from ChromaDB. Preferences are persisted in another collection and treated as explicit settings rather than conversation transcripts.

### “How would you make this safer and more robust?”

> I would avoid passing model-generated free-form commands to a shell. I would prefer narrowly scoped tools with validated arguments, add user confirmation for high-impact actions, and treat model output as untrusted input. I would also make the action protocol structured and validated, add focused tests for parsing and tool failures, and report provider/configuration errors clearly.

### “What would you improve next?”

> I would replace free-form action tags with schema-validated tool arguments, add tests around provider failover and dispatch, make safety policy explicit per tool, and improve memory management with relevance thresholds and controls for reviewing or deleting stored data.

## Source map for review

- Startup and modes: [`main.py`](./main.py)
- Request flow and dispatch: [`core/action.py`](./core/action.py)
- Action-to-function mappings: [`core/registry.py`](./core/registry.py)
- Provider sequence: [`brains/llm_brain.py`](./brains/llm_brain.py)
- Provider adapters: [`brains/llm_gemini.py`](./brains/llm_gemini.py), [`brains/llm_mistral.py`](./brains/llm_mistral.py), [`brains/llm_openRouter.py`](./brains/llm_openRouter.py)
- Prompt and action instructions: [`config/system_instruction.py`](./config/system_instruction.py)
- Persistent memory: [`memory/memory_chroma.py`](./memory/memory_chroma.py)
- Audio input/output: [`core/audio_engine.py`](./core/audio_engine.py)
- Tool implementations: [`tools/`](./tools/)
