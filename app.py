import streamlit as st
from components.sidebar import manage_sidebar
from components.chat import display_greeting, display_chat_history, handle_user_input, choose_chat
from components.chat_scroll import follow_chat, hide_page
from client.agent import config_fingerprint, get_hub, init_agent
from config.mcp_servers import McpConfigError, load_servers
from config.provider_setup import missing_setup
from components.other_devices import block_other_devices
from components.setup_guide import render_setup_guide
from config.settings import load_config

st.set_page_config(page_title="MediaMCP", page_icon="📁", layout="wide")
block_other_devices()

# Spacious layout width while preserving Streamlit's default chat input positioning
st.markdown(
    """
    <style>
    /* Expand main content container and bottom container to a comfortable width */
    [data-testid="stMainBlockContainer"],
    [data-testid="stBottomBlockContainer"] {
        max-width: min(1200px, 94vw) !important;
        margin-left: auto !important;
        margin-right: auto !important;
    }
    [data-testid="stBottomBlockContainer"] {
        padding-bottom: 1rem !important;
    }

    /* Clean Sidebar Layout with optional Pinned Bottom Action */
    /* Base = Chats view (already OK): keep tight */
    [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {
        display: flex !important;
        flex-direction: column !important;
        min-height: calc(100vh - 4.5rem) !important;
        padding-bottom: 1rem !important;
        gap: 0.35rem !important;
    }

    [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] > div {
        display: flex !important;
        flex-direction: column !important;
        flex: 1 1 auto !important;
        min-height: 100% !important;
        height: auto !important;
        gap: 0.35rem !important;
    }

    /* Tighten default stacking between header / toolbars / content */
    [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] > div > div {
        margin-top: 0 !important;
        margin-bottom: 0 !important;
        padding-top: 0 !important;
    }
    [data-testid="stSidebar"] h3 {
        margin-bottom: 0.25rem !important;
        padding-bottom: 0 !important;
        line-height: 1.3 !important;
    }
    [data-testid="stSidebar"] [data-testid="stCaptionContainer"] {
        margin-top: 0 !important;
        margin-bottom: 0.2rem !important;
        line-height: 1.4 !important;
    }
    /* Streamlit makes up for this margin with a negative one, which is replaced above */
    [data-testid="stSidebar"] [data-testid="stCaptionContainer"] > :last-child {
        margin-bottom: 0 !important;
    }
    /* Settings pages: keep fields and their notes together */
    [data-testid="stSidebar"] [data-testid="stExpanderDetails"] [data-testid="stVerticalBlock"] {
        gap: 0.6rem !important;
    }
    [data-testid="stSidebar"] hr {
        margin: 0.4rem 0 !important;
    }
    [data-testid="stSidebar"] [class*="st-key-model_row_"] {
        flex-wrap: nowrap !important;
    }
    /* Tools page: one compact card for each server */
    [data-testid="stSidebar"] [class*="st-key-mcp_server_"] {
        gap: 0.5rem !important;
    }
    [data-testid="stSidebar"] [class*="st-key-mcp_head_"] {
        flex-wrap: nowrap !important;
        gap: 0.5rem !important;
    }
    [data-testid="stSidebar"] [class*="st-key-mcp_head_"] button {
        min-height: 1.5rem !important;
        opacity: 0.7;
    }
    [data-testid="stSidebar"] [class*="st-key-mcp_head_"] button:hover {
        opacity: 1;
    }
    /* Settings views only (AI Config / Settings, detected via their
       Back buttons): looser Back -> subheader -> expander rhythm.
       Chats view is untouched. */
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_ai) [data-testid="stSidebarUserContent"],
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_media) [data-testid="stSidebarUserContent"],
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_mcp) [data-testid="stSidebarUserContent"],
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_ai) [data-testid="stSidebarUserContent"] > div,
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_media) [data-testid="stSidebarUserContent"] > div,
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_mcp) [data-testid="stSidebarUserContent"] > div {
        gap: 0.6rem !important;
    }
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_ai) h3,
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_media) h3 {
        margin-top: 0.35rem !important;
        margin-bottom: 0.35rem !important;
    }
    .st-key-btn_back_from_ai,
    .st-key-btn_back_from_media {
        margin-bottom: 0.15rem !important;
    }
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_ai) details[data-testid="stExpander"],
    [data-testid="stSidebar"]:has(.st-key-btn_back_from_media) details[data-testid="stExpander"] {
        margin-top: 0.15rem !important;
    }

    /* Pushes ONLY the bottom action container to the bottom.
       NOTE: no `:last-child` fallback — that was pinning the last chat
       row to the bottom and creating the huge header/content gap. */
    [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] > div > div:has(.st-key-sidebar_bottom_action) {
        margin-top: auto !important;
        position: sticky !important;
        bottom: 0 !important;
        padding-top: 1rem !important;
        padding-bottom: 0.5rem !important;
        backdrop-filter: blur(12px) !important;
        -webkit-backdrop-filter: blur(12px) !important;
        border-top: 1px solid rgba(255, 255, 255, 0.1) !important;
        z-index: 100 !important;
    }

    /* Remove any default box or background from the container */
    .st-key-sidebar_bottom_action {
        background: transparent !important;
        border: none !important;
        padding: 0 !important;
        margin: 0 !important;
        width: 100% !important;
    }

    .st-key-chat_scroll, [data-testid="stLayoutWrapper"]:has(> .st-key-chat_scroll) { display: none; }

    /* --- Chat: what the assistant is doing, and links to files --- */
    @keyframes mediamcp-spin { to { transform: rotate(360deg); } }
    .mediamcp-status {
        display: flex;
        align-items: center;
        gap: 8px;
        opacity: 0.75;
        font-size: 0.9rem;
        padding: 0.25rem 0;
        margin-bottom: 1rem;  /* Like a paragraph, so it lines up with the avatar. */
    }
    .mediamcp-spinner {
        width: 14px;
        height: 14px;
        border: 2px solid rgba(128, 128, 128, 0.3);
        border-top-color: currentColor;
        border-radius: 50%;
        animation: mediamcp-spin 0.8s linear infinite;
        flex-shrink: 0;
    }
    /* Attached files: a card for one, rows in a shared frame for several */
    [class*="st-key-file_card_"], [class*="st-key-file_row_"] { --file-color: #8b949e; flex-wrap: nowrap !important; }
    [class*="st-key-file_"][class*="_image_"] { --file-color: #39c5cf; }
    [class*="st-key-file_"][class*="_video_"] { --file-color: #7c8cff; }
    [class*="st-key-file_"][class*="_slides_"] { --file-color: #f0883e; }
    [class*="st-key-file_"][class*="_table_"] { --file-color: #3fb950; }
    [class*="st-key-file_"][class*="_pdf_"] { --file-color: #f85149; }
    [class*="st-key-file_"][class*="_code_"] { --file-color: #a371f7; }
    [class*="st-key-file_"][class*="_audio_"] { --file-color: #db61a2; }
    [class*="st-key-file_"][class*="_text_"] { --file-color: #4da3ff; }
    [class*="st-key-file_card_"], [class*="st-key-file_row_"] {
        align-items: stretch !important;
        border-radius: 10px;
        overflow: hidden;
    }
    [class*="st-key-file_card_"] {
        border: 1px solid color-mix(in srgb, currentColor 18%, transparent);
        background: color-mix(in srgb, currentColor 4%, transparent);
    }
    [class*="st-key-file_"] [class*="st-key-open_"] { flex: 1 1 auto !important; min-width: 0 !important; }
    [class*="st-key-file_"] [class*="st-key-show_"] { flex: none !important; width: auto !important; height: auto !important; }
    [class*="st-key-file_"] button {
        border-radius: 0 !important;
        padding: 0.5rem !important;
        color: inherit !important;
    }
    [class*="st-key-file_"] button:hover:not(:disabled) {
        background: color-mix(in srgb, currentColor 9%, transparent) !important;
    }
    [class*="st-key-file_"] [class*="st-key-open_"] button {
        justify-content: flex-start !important;
        text-align: left !important;
        width: 100% !important;
    }
    [class*="st-key-file_"] [class*="st-key-open_"] button > div,
    [class*="st-key-file_"] [class*="st-key-open_"] button > div > span {
        display: flex !important;
        align-items: center !important;
        justify-content: flex-start !important;
        gap: 0.7rem !important;
        width: 100%;
        min-width: 0;
    }
    [class*="st-key-file_"] [class*="st-key-open_"] button > div > span > span:first-child {
        flex: none;
        width: 2.4rem;  /* Otherwise only as wide as a normal icon, and the tile sticks out. */
        height: 2.4rem;
        margin: 0;
    }
    [class*="st-key-file_"] [class*="st-key-open_"] [data-testid="stIconMaterial"] {
        display: grid !important;
        place-items: center;
        width: 2.4rem !important;
        height: 2.4rem !important;
        margin: 0 !important;
        border-radius: 8px;
        font-size: 1.35rem !important;
        color: var(--file-color) !important;
        background: color-mix(in srgb, var(--file-color) 16%, transparent);
    }
    [class*="st-key-file_"] [class*="st-key-open_"] [data-testid="stMarkdownContainer"] { flex: 1; min-width: 0; }
    [class*="st-key-file_"] [class*="st-key-open_"] p { font-size: 0.8rem !important; line-height: 1.4; }
    [class*="st-key-file_"] [class*="st-key-open_"] p strong {
        display: block;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
        font-size: 0.95rem;
        font-weight: 500;
    }
    /* The folder button is the right end of the card, as high as the rest */
    [class*="st-key-file_"] [class*="st-key-show_"] { display: flex; }
    [class*="st-key-file_"] [class*="st-key-show_"] div:has(button),
    [class*="st-key-file_"] [class*="st-key-show_"] span:has(button) { height: 100% !important; }
    [class*="st-key-file_"] [class*="st-key-show_"] button {
        height: 100% !important;
        width: 3rem !important;
        border-left: 1px solid color-mix(in srgb, currentColor 14%, transparent) !important;
    }
    [class*="st-key-file_"] [class*="st-key-show_"] [data-testid="stIconMaterial"] { opacity: 0.7; }
    [class*="st-key-file_"] [class*="st-key-show_"] button:hover [data-testid="stIconMaterial"] { opacity: 1; }
    /* The preview of a photo or video: never higher than the page */
    [class*="st-key-preview_"] :is(img, video) { max-height: 65vh; object-fit: contain; }
    [class*="st-key-files_"] [data-testid="stExpanderDetails"] { padding: 0.35rem !important; }
    [class*="st-key-files_"] [data-testid="stExpanderDetails"] [data-testid="stVerticalBlock"] { gap: 0.1rem !important; }

    a.mediamcp-file-link {
        color: #4da3ff !important;
        text-decoration: underline !important;
        text-underline-offset: 3px;
    }
    a.mediamcp-file-link:hover {
        color: #82c0ff !important;
    }

    /* --- Sidebar toolbars: stay usable when sidebar is dragged narrow --- */
    .st-key-sidebar_header_toolbar div[data-testid="stHorizontalBlock"] {
        flex-wrap: wrap !important;
        gap: 0.4rem !important;
    }
    .st-key-sidebar_header_toolbar div[data-testid="stHorizontalBlock"] > div {
        flex: 1 1 max-content !important;  /* As wide as its text needs. */
        width: auto !important;
        min-width: 72px !important;
    }
    .st-key-sidebar_header_toolbar button {
        width: 100% !important;
        padding: 0 0.35rem !important;
        min-height: 2.35rem !important;
        white-space: nowrap !important;
        overflow: hidden !important;
        text-overflow: ellipsis !important;
    }
    /* Back-to-chats buttons are full-width already; keep them left-aligned */
    .st-key-btn_back_from_ai button,
    .st-key-btn_back_from_media button,
    .st-key-btn_back_from_mcp button {
        justify-content: flex-start !important;
        text-align: left !important;
        white-space: nowrap !important;
        overflow: hidden !important;
    }
    /* Path/pattern remove buttons (allowed, media pending) */
    [data-testid="stSidebar"] div[class*="st-key-del_allowed_"] button,
    [data-testid="stSidebar"] div[class*="st-key-del_media_temp_"] button {
        min-height: 1.85rem !important;
        height: 1.85rem !important;
        width: 1.85rem !important;
        padding: 0 !important;
        border-radius: 6px !important;
        background: transparent !important;
        border: 1px solid transparent !important;
        opacity: 0.4;
        transition: all 0.2s ease !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-del_allowed_"] button:hover,
    [data-testid="stSidebar"] div[class*="st-key-del_media_temp_"] button:hover {
        opacity: 1 !important;
        background: rgba(239, 68, 68, 0.18) !important;
        border: 1px solid rgba(239, 68, 68, 0.4) !important;
        color: #ef4444 !important;
    }

    /* Hide Streamlit's automatic "Press Enter to submit form" hint inside
       sidebar forms — the Add inputs already explain that Enter adds. */
    [data-testid="stSidebar"] [data-testid="InputInstructions"] {
        display: none !important;
    }

    </style>
    """,
    unsafe_allow_html=True,
)


# Setup session state
choose_chat()

if "media_feedback" not in st.session_state:
    st.session_state.media_feedback = None
if "allowed_feedback" not in st.session_state:
    st.session_state.allowed_feedback = None

# Manage sidebar
manage_sidebar()

# Initialize the agent — fingerprint ensures switching provider/model/keys
# automatically invalidates the cached agent (previously stuck on old provider).
_cfg_snapshot = load_config()
_fingerprint = config_fingerprint(_cfg_snapshot)
# Match the running MCP servers to the settings; only changed ones are touched.
hub = get_hub()
try:
    _servers = load_servers()
except McpConfigError as e:
    _servers = []
    st.error(f"⚠️ Every tool is off, because the server settings can't be used.\n\n{e}")
with st.spinner("Connecting to MCP servers…"):
    _servers_changed = hub.sync(_servers)
if _servers_changed and st.session_state.sidebar_view == "mcp_settings":
    st.rerun()  # The page was drawn before the servers changed.

_missing = missing_setup(_cfg_snapshot)
agent = None
if not _missing:
    try:
        with st.spinner("Getting the assistant ready…"):
            agent = init_agent((_fingerprint, hub.version))
    except Exception as e:
        st.error(f"Failed to initialize agent: {e}")
if not _missing:
    follow_chat(st.session_state.active_session_id if st.session_state.messages else None)
curtain = st.empty()
# Display greeting on empty chat, otherwise show conversation history
welcome = st.empty()
# Only messages go in `chat`. Anything else in between would move them to another
# place on the next draw, and the old ones stay visible until that is finished.
# Another chat goes in the other of two places, so that the last one is removed at
# once. In the same place, its messages would stay until everything is drawn.
if st.session_state.get("drawn_chat") != st.session_state.active_session_id:
    st.session_state.drawn_chat = st.session_state.active_session_id
    st.session_state.chat_place = 1 - st.session_state.get("chat_place", 1)
    if st.session_state.messages:
        hide_page(curtain)
_places = [st.container() if place == st.session_state.chat_place else st.empty() for place in (0, 1)]
chat = _places[st.session_state.chat_place]
if _missing:
    with welcome.container():
        render_setup_guide(_cfg_snapshot, _missing)
elif not st.session_state.messages:
    with welcome.container():
        st.title("📁 MediaMCP")
        display_greeting()
retry_spot = None
if st.session_state.messages:
    with chat:
        retry_spot = display_chat_history()
curtain.empty()

# Check agent readiness
if _missing:
    pass  # There is nothing to chat with yet.
elif agent is None:
    if st.button("🔄 Try again"):
        init_agent.clear()
        st.rerun()
    st.bottom.chat_input("The AI model couldn't be loaded", disabled=True)
else:
    # Handle user input when agent is ready
    handle_user_input(agent, welcome, chat, retry_spot)
