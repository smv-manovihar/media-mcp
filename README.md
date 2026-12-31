# MediaMCP - Intelligent Local Media Management 🧠

Chat with your local photo and document library using the power of AI! 🤖 MediaMCP combines local vision models for **privacy** 🛡️ with your choice of LLM provider (OpenAI, Anthropic, Google, Groq, OpenRouter, Ollama, or any OpenAI-compatible endpoint) to create an intelligent, conversational media experience.

Your library is indexed right on your machine for fast, private search. The LLM acts as a smart orchestrator, understanding your **natural language commands** 🗣️ to search, organize, and manage your files.

-----

## Core Features ✨

### 💬 Conversational Media Chat
  - Chat with your media library in plain language, no commands or syntax to learn
  - Past conversations are saved and searchable on your device. The app opens in a new chat, and reloading the page keeps the one you're in
  - The assistant names each chat, and you can rename it or ask for a new name
  - See the assistant's reasoning and which actions it took, step by step: what each tool was given, what it returned, and whether it failed
  - If an answer fails, **Retry** goes on from where it stopped, without repeating what is done. **Start over** answers from the beginning
  - Remembers the whole chat: all of it is sent to the model while it fits your limit. After that the older part is summed up, and the assistant can search the saved chat for details, including what tools returned. The chat shows where that happened and what the summary says
  - Token usage shown for transparency on every reply, including how much the provider could reuse from earlier messages and how full the model's context is
  - Attach one or more files to a message: each one is a compact card. A click shows a photo or plays a video over the chat, and opens other files
  - Attached files are used where they already are on your computer, not copied. Only ones without an original, like pasted screenshots, are saved, until you delete the chat
  - Results show image grids with links to open or reveal files on your computer
  - Custom instructions and creativity control for the assistant
  - Use it from your phone or another computer on your network, if you allow it

### 🔎 Semantic Image Search
  - Find photos by describing them, e.g. *"sunset photos"*
  - Find visually similar photos from a reference image
  - Filter photos by camera, location, size, or GPS availability
  - Inspect any photo for details: colors, camera info, location, and content tags
  - With Visual AI on, the assistant can look at the photos it finds: itself if the chat model can see and has the same provider, or through a description by the vision model

### 📂 Natural-Language File Management
  - Browse, search, and get info about files and folders by asking in chat
  - Create folders, read documents, change parts of text files, copy, move, rename, and delete files
  - Works only with the folders and files you explicitly allow, for safety
  - Moves, renames, edits and replaces files right away. The assistant is told to ask you in the chat before it deletes anything
  - Two ways to use a file from anywhere else, both read-only: attach it, which lets the assistant read it in that chat, or write its full path in a message and choose whether to allow it once or for that chat
  - Reads common formats: PDFs, Word, Excel, PowerPoint, CSV, notebooks, archives, and code/text files
  - Cleans up identical copies in a folder when you ask
  - Exports your photo metadata to a spreadsheet file with filters

### 🖼️ Smart Media Indexing
  - New, changed, moved, or deleted files are detected automatically
  - Photos are indexed locally for fast similarity search
  - Photo details (camera, date, location) extracted automatically, including city/country lookup from GPS
  - Background scanning with progress and cancel, so the app stays responsive
  - Custom exclusion rules to skip folders or file types you don't want indexed

### 🌐 Web Search
  - Ask questions that need current or web knowledge
  - Get summarized answers with source links
  - Can read and summarize the content of a web page, which is kept for a day
  - Searches go to [Exa](https://exa.ai), which needs no key up to a limit, then to other search engines and Wikipedia

### 🔌 Works With Your Choice of AI Provider
  - Supports OpenAI, Anthropic, Google, Groq, OpenRouter, local Ollama, or any compatible provider
  - A guide in the app helps you connect the first one, starting with the free options
  - Switch providers and models from the sidebar, with automatic model listing
  - Set how much of a chat the model gets at most: 128,000 tokens by default, or 16,384 for local Ollama models, to fit your computer's memory
  - Optional separate vision model for richer photo descriptions, otherwise photo analysis stays fully local

### 🔒 Privacy-First, With One Trade-off
  - Indexing, photo analysis, file operations, and chat history all stay on your device
  - Your chat text is sent to your chosen AI provider, along with any file content the assistant reads to answer you and, with Visual AI on, any photo it looks at
  - If a photo has a GPS position, that position is sent to [OpenStreetMap](https://www.openstreetmap.org) to look up the city and country
  - For fully offline chat, use a local provider such as Ollama
  - For better privacy, use self hosted and local models so your content stays on your own machine

> **Heads up:** chat text plus any file content the assistant reads and, with Visual AI on, any photo it looks at are shared with your chosen AI provider. For the best privacy, use self hosted or local models.

-----

## Limitations ⚠️

  - Images only for content search, videos and audio can be managed and previewed but are not indexed by content, with no keyframe or scene detection
  - Slow initial scan, large libraries take time to index on first run, use local disk space for the index, and run faster with a GPU. Photo search also downloads its model once, about 800 MB
  - Internet needed for cloud AI providers, web search, location name lookups, and the first downloads. After those, a local provider works offline
  - Text-based document reading, scanned files without selectable text, handwritten notes, and complex layouts may not read well
  - Chats longer than the model can read are summed up, and a summary can miss details. The assistant can look them up in the saved chat, but it has to think of doing so
  - Single local user, chat history and indexes live on your machine, with no accounts, password, or cloud sync. Everyone who can open the app sees the same chats
  - AI-dependent accuracy, search results and file actions follow the model's interpretation, so complex requests may need rephrasing or confirmation

-----

## How It Works 🗺️

MediaMCP uses a hybrid model that balances privacy and power:

1.  **💻 Local Processing**: Your photos are analyzed on your computer and indexed for search. The index itself stays local.
2.  **🗣️ Language Understanding**: When you type a message, it is sent to your chosen AI provider, together with any file content or photo the assistant needs to read to answer you.
3.  **🤖 Reasoning & Tool Use**: The AI figures out which local actions to take, searching photos, managing files, or searching the web.
4.  **⚙️ Execution**: The actions run locally on your machine, inside your allowed folders.
5.  **✅ Response**: The AI reviews the results and replies in chat with previews, links, and an explanation.

-----

## Project Roadmap 🚀

#### ✅ **Implemented**

  - 🗂️ **File operations by chat**: browse, create, read, copy, move, rename, delete, duplicate cleanup, metadata export
  - 🔄 **Incremental media scanning**: detects new, updated, moved, or removed files in the background
  - 🔎 **Photo search**: search by description, by similar photo, or by camera/location filters
  - 🤖 **Conversational assistant**: explains its reasoning, keeps chat history, supports attachments and custom instructions
  - 🌐 **Web search**: answers with summaries and source links
  - 📸 **Photo and video details**: camera info, dates, GPS-based location lookup, plus length, resolution, and codecs for videos
  - 📄 **Document reading**: PDFs, office files, spreadsheets, presentations, notebooks, archives, and code/text
  - 🔌 **Multiple AI providers**: OpenAI, Anthropic, Google, Groq, OpenRouter, Ollama, or custom endpoints, with optional vision model
  - 🧩 **Modular MCP servers**: switch servers or single tools on and off, and add your own
  - 👀 **Direct image input**: attached images go straight to chat models that can see them
  - 📰 **Web page reading**: pages fetched as clean Markdown and cached for a day
  - 📎 **Files used in place**: attached files are read where they are instead of being copied
  - 📱 **Other devices**: optional access from your phone or another computer on your network

#### 🔜 **In Progress & Future Goals**

  - 🗂️ **Automatic organization**: suggest folder placements by photo content, e.g. grouping vacation photos by city
  - 🎬 **Video understanding**: content search, keyframe extraction, and scene detection

-----

## Getting Started 🏁

### 1\. Prerequisites ✅

  - [Git](https://git-scm.com/)
  - [Python 3.11+](https://www.python.org/downloads/)
  - Large language model and multimodal LLM access (OpenAI, Anthropic, Google, Groq, or OpenRouter, or local [Ollama](https://ollama.com/) / any OpenAI-compatible endpoint)

### 2\. Clone the Repository 📂

Open your terminal and run the following commands:

```bash
git clone https://github.com/smv-manovihar/media-mcp.git
cd media-mcp
```

### 3\. Install Dependencies with `uv` 📦

This project uses `uv`, a fast Python package manager.

```bash
# First, install uv
pip install uv

# Then, install project dependencies
uv sync
```

### 4\. Run the Application 🚀

```bash
uv run launch.py
# or: uv run streamlit run app.py
```

The app starts its MCP servers itself, so there is nothing else to run. `launch.py` also starts the app again if it stops or no longer answers.

The **MediaMCP chat interface** will open in your browser at `http://localhost:8501`. 🎉

#### File changes 📝

The assistant moves, renames, edits and replaces files in your allowed folders right away. Before it deletes something, it is told to say what would go and to wait for your yes in the chat. That is an instruction to the AI model, not a lock in the app, and deleted files don't go to the recycle bin. So allow only folders you have a copy of, or switch off tools like `delete` under **🔌 Tools**.

#### Use it from your phone or another computer 📱

Only this computer can open the app at first. To change that, turn on **⚙️ Settings → 📱 Other devices can open MediaMCP** in the sidebar, and open the address shown there on a device on the same network. If it doesn't load, check that your firewall allows it.

> **⚠️ Important**: There is no password. While this is on, anyone on your network can read your chats, change the settings, and change or delete files in your allowed folders. Leave it off on networks you share with people you don't trust.

Links that open a file or show it in its folder only work on the computer the app runs on. So does giving permission for files outside your allowed folders.

### 5\. Configure via UI / User Config ⚙️

No `.env` file is required! All settings and credentials are managed directly through the user configuration file (`config/config.json`) and the application sidebar:

1. **AI Provider & API Keys**: Without one, the chat page shows where to get a key, free options first, and lets you connect right there. You can also change it later under **🧠 AI → 🔌 Provider & Credentials**.
2. **Model Selection**: Choose your chat model under **🧠 AI → 🧠 Model & Parameters**. The list comes from your provider.
3. **Files the assistant can use**: Add whole folders or only certain files under **⚙️ Settings → 📂 Allowed Paths**. The assistant can read, change and delete them. **Scan Files** makes them findable by name.
4. **Photos to search**: Add their folders, or single photos, under **⚙️ Settings → 🖼️ Media Index Paths**, then press **Save & Scan**. Photos can only be found by description after a scan.
5. **Names to skip (Optional)**: Add files and folders that scans should leave out under **⚙️ Settings → 🚫 Excluded Names**.
6. **Visual AI (Optional)**: Choose a vision model under **🧠 AI → 👁️ Visual AI** for richer photo descriptions.

All choices and keys are saved locally in `config/config.json`. On Windows the keys in it are encrypted for your account; on other systems they are saved as plain text. A new setup has no allowed folders until you add some.

> **💡 Note**: Standard environment variables (e.g. `OPENAI_API_KEY`, `GOOGLE_API_KEY`, `GROQ_API_KEY`, `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`) are still supported as optional fallbacks if you prefer them.

### 6\. MCP Servers & Tools 🔌

Open **🔌 Tools** in the sidebar to choose what the assistant can use. Changes apply straight away.

| Built-in server | What it does |
| --- | --- |
| 📂 Files | Browse, read, search and organise files in your allowed folders |
| 🖼️ Images | Search and inspect photos, and get the details of photos and videos |
| 🌐 Web Search | Search the web and read pages |

  - **Switch a server on or off** with its toggle, or open its tool list to switch off single tools, e.g. `delete`.
  - **Add your own** under **➕ Add a server**: paste its URL (streamable HTTP or SSE), a local command (stdio), or the JSON from the server's instructions. It is tried out before it is added.
  - Tools are listed in two groups: those that only look, and those that can change things.

> **⚠️ Important**: A command you add runs on your computer with your permissions. Only add servers you trust.

Settings are saved in `config/mcp_servers.json`, which can hold keys and is ignored by git. The assistant's file tools can't open the `config` folder.

**For developers**: each built-in server is one file in `servers/`, listed in `servers/registry.py`. To run one on its own, or use it from another MCP client:

```bash
uv run python -m servers files            # streamable HTTP at http://127.0.0.1:8101/mcp
uv run python -m servers files --stdio    # stdio, e.g. for Claude Desktop
```

Run the tests with `uv run python -m unittest discover -s tests`.

| Folder | What is in it |
| --- | --- |
| `app.py`, `components/` | The pages, built with Streamlit |
| `client/` | The assistant: its model, its instructions, and the connections to the MCP servers |
| `servers/` | The built-in MCP servers, and what they may touch (`access.py`) |
| `config/` | Settings and the setup of AI providers |
| `utils/`, `helpers/` | Indexing, reading files, saved chats, and web pages |
| `tests/` | The tests |

These are made while the app runs, and git ignores them: `database/` (chats and the index), `models/` (the photo search model), `cache/` (web pages and pasted files) and `logs/` (output of servers you added).

### 7\. Something Not Working? 🔧

| What you see | What to do |
| --- | --- |
| "Access denied … outside the allowed folders" | Add the folder or file under **⚙️ Settings → 📂 Allowed Paths**, or attach the file |
| A photo or file isn't found | Scan again: **Save & Scan** for photos, **Scan Files** for other files |
| Ollama forgets things or can't use tools | Update Ollama, and set a longer context length under **🧠 AI → 🧠 Model & Parameters** |
| "Rate limit exceeded" | Wait a minute, or choose another model or provider |
| An added server doesn't connect | Its card under **🔌 Tools** shows why. Servers started by a command also write to `logs/` |

-----

## Contributing 🤝

Contributions are highly welcome\! Whether it's a bug fix, a new feature, or a documentation improvement, please feel free to open an issue or submit a pull request. 💖