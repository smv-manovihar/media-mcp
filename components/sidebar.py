# sidebar.py
from contextlib import contextmanager

import streamlit as st
import os
from pathlib import Path
from config.settings import (
    DEFAULT_CONTEXT_LENGTH,
    MIN_CONTEXT_LENGTH,
    load_config,
    save_config,
    DEFAULT_EXCLUSIONS,
    PROVIDER_DEFAULTS,
    ATTACHMENTS_DIR,
    WEB_CACHE_DIR,
    fetch_provider_models,
)
from client import chat_names
from client.agent import get_hub
from config.provider_setup import GUIDES, suggest_model
from client.image_input import detect_image_support
from components.chat_list import chat_list
from components.mcp_settings import render_mcp_settings
from components.other_devices import render_other_devices
from utils.fileops_utils import scan_files
from utils.background_tasks import scan_manager
from utils import chat_store
from utils.session_url import sync_session_url
from utils.attachments import remove_unused_copies


@st.cache_data(ttl=300, show_spinner=False)
def _get_provider_models(provider: str, api_key: str, base_url: str, text_only: bool = True):
    """Cached call to fetch models directly from provider /models endpoint."""
    return fetch_provider_models(provider, api_key, base_url, text_only=text_only)


def _dismiss_media_feedback():
    st.session_state.media_feedback = None


def _dismiss_allowed_feedback():
    st.session_state.allowed_feedback = None


def _save_excluded_names():
    """Save the names as soon as one is added or removed."""
    names = []
    for entry in st.session_state.excluded_names:
        name = entry.strip().strip("'\"").strip()
        if "/" in name or "\\" in name:
            st.toast(f"Use only the name, not a path: {name}")
        elif name in DEFAULT_EXCLUSIONS:
            st.toast(f"{name} is always skipped already.")
        elif name and name not in names:
            names.append(name)
    st.session_state.excluded_names = names

    cfg = load_config()
    cfg.user_exclusion_paths = names
    _persist_config(cfg)


@st.fragment(run_every="1s")
def _render_scan_progress(expected_task_type: str):
    """Render live scan progress and results without blocking the main app thread."""
    status = scan_manager.get_status()
    if status.get("task_type") != expected_task_type or status.get("status") == "idle":
        return

    st.markdown("---")
    curr_status = status.get("status")
    if curr_status == "running":
        st.markdown(f"**⏳ Scanning in background...**")
        prog = float(status.get("progress") or 0.0)
        desc = status.get("current_step") or "Processing..."
        st.progress(prog, text=desc)
        if st.button("🛑 Cancel Scan", key=f"btn_cancel_scan_{expected_task_type}", width="stretch"):
            scan_manager.cancel()
            st.rerun()
    elif curr_status == "done":
        res = status.get("result") or {}
        if expected_task_type == "media":
            result_md = (
                f"**Scan Complete:**\n"
                f"- Total: `{res.get('total_media_count', 0)}`\n"
                f"- New: `{res.get('new_media_count', 0)}`\n"
                f"- Updated: `{res.get('updated_media_count', 0)}`\n"
                f"- Deleted: `{res.get('deleted_media_count', 0)}`\n"
                f"- Excluded: `{res.get('excluded_media_count', 0)}`"
            )
        else:
            result_md = (
                f"**Scan Complete:**\n"
                f"- Found: `{res.get('found', 0)}`\n"
                f"- New: `{res.get('new', 0)}`\n"
                f"- Updated: `{res.get('updated', 0)}`\n"
                f"- Deleted: `{res.get('deleted', 0)}`\n"
                f"- Excluded: `{res.get('excluded', 0)}`"
            )
        st.success(result_md)
        if st.button("OK", key=f"btn_dismiss_scan_{expected_task_type}", width="stretch"):
            scan_manager.clear()
            st.rerun()
    elif curr_status == "error":
        st.error(f"❌ Scan failed: {status.get('error')}")
        if st.button("OK", key=f"btn_dismiss_scan_err_{expected_task_type}", width="stretch"):
            scan_manager.clear()
            st.rerun()
    elif curr_status == "cancelled":
        st.warning("⚠️ Scan was cancelled by user.")
        if st.button("OK", key=f"btn_dismiss_scan_canc_{expected_task_type}", width="stretch"):
            scan_manager.clear()
            st.rerun()


def _persist_config(cfg):
    """Saves the config object to file."""
    save_config(cfg)


@st.dialog("Custom Instructions", width="large")
def _edit_custom_instructions_dialog():
    cfg = load_config()
    current_instructions = (
        getattr(cfg, "llm_custom_instructions", None)
        or getattr(cfg, "llm_system_prompt", "")
    ).strip()

    st.markdown(
        "Define custom behavioral rules, preferred formatting, tone, or domain guidelines for MediaMCP. "
        "The core persona, MCP tool handling, and media rendering formats are safely managed by the app."
    )
    new_instructions = st.text_area(
        "Custom Instructions",
        value=current_instructions,
        height=320,
        placeholder="e.g. Always respond in concise bullet points.\nPrioritize high-resolution photos.\nExplain technical details simply.",
        key="dialog_custom_instructions_textarea",
        help="These instructions are safely injected into the model prompt to personalize its responses.",
        label_visibility="collapsed",
    )

    col1, col2 = st.columns([1, 1])
    if col1.button("Clear Instructions", key="dialog_btn_clear_custom_inst", width="stretch"):
        cfg.llm_custom_instructions = ""
        cfg.llm_system_prompt = ""
        _persist_config(cfg)
        from client.agent import init_agent
        init_agent.clear()
        st.success("Custom instructions cleared!")
        st.rerun()

    if col2.button("Save Changes", key="dialog_btn_save_custom_inst", type="primary", width="stretch"):
        cfg.llm_custom_instructions = new_instructions.strip()
        cfg.llm_system_prompt = new_instructions.strip()
        _persist_config(cfg)
        from client.agent import init_agent
        init_agent.clear()
        st.success("Custom instructions saved successfully!")
        st.rerun()


_edit_system_prompt_dialog = _edit_custom_instructions_dialog


def _show_view(view: str):
    st.session_state.sidebar_view = view


def _open_chat(chat_id: str, messages: list):
    st.session_state.active_session_id = chat_id
    st.session_state.messages = messages
    sync_session_url(chat_id)


def _new_chat():
    if st.session_state.messages or not st.session_state.get("active_session_id"):
        _open_chat(chat_store.create_session("New Chat"), [])


def _on_chat_action(action: dict):
    """What was clicked in the chat list. Runs before the page is drawn again."""
    chat_id = action["id"]
    if not chat_store.get_session(chat_id):
        return  # Deleted in another tab.
    if action["type"] == "open":
        _open_chat(chat_id, chat_store.get_session_messages(chat_id))
    elif action["type"] == "rename":
        name = " ".join(str(action.get("name") or "").split())[: chat_names.MAX_NAME]
        if name:
            chat_store.rename_session(chat_id, name)
    elif action["type"] == "suggest":
        chat_names.suggest_name(chat_id)
        st.session_state.name_asked_for = chat_id
    elif action["type"] == "delete":
        chat_store.delete_session(chat_id)
        remove_unused_copies()
        if chat_id == st.session_state.get("active_session_id"):
            _open_chat(chat_store.create_session("New Chat"), [])


@st.fragment(run_every="1s")
def _wait_for_name():
    """Draw the chat list again as soon as the model has named a chat."""
    if not chat_names.being_named():
        st.rerun()


def manage_sidebar():
    with st.sidebar:
        if "sidebar_view" not in st.session_state:
            st.session_state.sidebar_view = "chats"

        view = st.session_state.sidebar_view

        if view == "chats":
            # AI / Folders shortcuts sit at the very top, above the Chats header.
            with st.container(key="sidebar_header_toolbar"):
                col_ai, col_media, col_mcp = st.columns(3, gap="small")
                col_ai.button("🧠 AI", key="btn_toggle_to_ai_settings", help="AI Provider & Model Settings", width="stretch",
                              on_click=_show_view, args=("ai_settings",))
                col_media.button("📁 Folders", key="btn_toggle_to_media_settings", help="Media Paths & Indexing", width="stretch",
                                 on_click=_show_view, args=("media_settings",))
                col_mcp.button("🔌 Tools", key="btn_toggle_to_mcp_settings", help="MCP Servers & Tools", width="stretch",
                               on_click=_show_view, args=("mcp_settings",))

            st.subheader("💬 Chats")
            try:
                _active_cfg = load_config()
                st.caption(f"Active: **{_active_cfg.llm_provider}** / `{_active_cfg.llm_model or 'no model set'}`")
            except Exception:
                pass

            st.button("➕ New Chat", width="stretch", type="primary", key="sidebar_btn_new_chat",
                      on_click=_new_chat)

            # Search bar
            search_query = st.text_input(
                "Search chats",
                placeholder="🔍 Search conversations...",
                key="sidebar_chat_search",
                label_visibility="collapsed",
            )

            # Load sessions (filtered or all)
            active_id = st.session_state.get("active_session_id")
            if search_query and search_query.strip():
                sessions = chat_store.search_sessions(search_query)
            else:
                sessions = chat_store.list_sessions(active_session_id=active_id)

            if not sessions and not search_query:
                if not active_id or not chat_store.get_session(active_id):
                    new_id = chat_store.create_session("New Chat")
                    st.session_state.active_session_id = new_id
                    sync_session_url(new_id)
                    active_id = new_id
                sessions = chat_store.list_sessions(active_session_id=active_id)

            count_label = f"{len(sessions)} result{'s' if len(sessions) != 1 else ''}" if search_query else f"{len(sessions)} chat{'s' if len(sessions) != 1 else ''}"
            st.caption(count_label)

            naming = chat_names.being_named()
            chat_list(
                [
                    {
                        "id": s["id"],
                        "name": (s.get("title") or "New Chat").strip(),
                        "active": s["id"] == active_id,
                        "naming": s["id"] in naming,
                        "details": f"Messages: {s.get('msg_count', 0)}\nUpdated: {s.get('updated_at', '')[:10]}",
                    }
                    for s in sessions[:50]
                ],
                _on_chat_action,
            )
            if naming:
                _wait_for_name()
            problem = chat_names.take_error(st.session_state.get("name_asked_for"))
            if problem:
                st.toast(problem, icon="⚠️")

        elif view == "ai_settings":
            st.button("⬅️ Back to Chats", key="btn_back_from_ai", help="Back to Chats", width="stretch",
                      on_click=_show_view, args=("chats",))
            st.subheader("🧠 AI Config")

            _render_ai_settings()

        elif view == "media_settings":
            st.button("⬅️ Back to Chats", key="btn_back_from_media", help="Back to Chats", width="stretch",
                      on_click=_show_view, args=("chats",))
            st.subheader("📁 Paths & Rules")

            _render_media_settings()

        elif view == "mcp_settings":
            st.button("⬅️ Back to Chats", key="btn_back_from_mcp", help="Back to Chats", width="stretch",
                      on_click=_show_view, args=("chats",))
            st.subheader("🔌 MCP Servers")

            render_mcp_settings(get_hub())


@contextmanager
def _beside_refresh(key: str):
    """Put a model field in a row with the button that loads the models again."""
    with st.container(key=f"model_row_{key}", horizontal=True, vertical_alignment="bottom", gap="small"):
        yield
        st.button("🔄", key=key, help="Load the list of models again", on_click=_get_provider_models.clear)


def _context_length_input(current: int):
    def save():
        cfg = load_config()
        cfg.llm_context_length = int(st.session_state.sidebar_context_length)
        _persist_config(cfg)  # The agent is built again, see config_fingerprint.

    chosen = st.number_input(
        "Context length (tokens)",
        min_value=MIN_CONTEXT_LENGTH,
        value=current,
        step=1024,
        key="sidebar_context_length",
        help="How much the model can take in at once: instructions, tools, the chat and what it reads. "
        f"More needs more memory and can be slower. The default is {DEFAULT_CONTEXT_LENGTH:,}.",
        on_change=save,
    )
    if chosen < 8192:
        st.warning(
            "The instructions and tools alone take about 5,000 tokens. With less than 8,192, the model "
            "can lose the start of the chat. Switching off tools you don't need helps."
        )


def _render_ai_settings():
    config = load_config()

    provider_keys = list(PROVIDER_DEFAULTS.keys())
    current_provider = config.llm_provider if config.llm_provider in provider_keys else "openai"
    current_idx = provider_keys.index(current_provider)
    current_preset = PROVIDER_DEFAULTS[current_provider]
    current_saved_key = config.get_api_key_for_provider(current_provider) or config.llm_api_key
    missing_key_on_load = current_preset.get("requires_api_key", False) and not current_saved_key

    # Callback when provider is changed in selectbox
    def _on_provider_change():
        new_provider = st.session_state.get("sidebar_provider_setup_select")
        if not new_provider or new_provider not in provider_keys:
            return
        cfg = load_config()
        if new_provider != cfg.llm_provider:
            cfg.llm_provider = new_provider
            # Restore saved API key and base URL for this provider
            saved_key = cfg.get_api_key_for_provider(new_provider) or ""
            cfg.llm_api_key = saved_key
            cfg.llm_base_url = PROVIDER_DEFAULTS[new_provider].get("base_url", "")
            # Restore previously selected model for this provider, if any
            saved_model = cfg.get_model_for_provider(new_provider) or ""
            cfg.llm_model = saved_model
            _persist_config(cfg)
            from client.agent import init_agent
            init_agent.clear()

    # --- 1. Provider & Connection Setup ---
    with st.expander("🔌 Provider & Credentials", expanded=missing_key_on_load):
        selected_provider = st.selectbox(
            "Active Provider",
            options=provider_keys,
            index=current_idx,
            format_func=lambda k: PROVIDER_DEFAULTS[k]["name"],
            key="sidebar_provider_setup_select",
            on_change=_on_provider_change,
        )

        preset = PROVIDER_DEFAULTS[selected_provider]
        requires_key = preset.get("requires_api_key", False)

        saved_key = config.get_api_key_for_provider(selected_provider)
        if not saved_key and selected_provider == config.llm_provider:
            saved_key = config.llm_api_key

        def _on_key_change():
            typed_key = st.session_state.get(f"sidebar_api_key_input_{selected_provider}", "").strip()
            cfg = load_config()
            cfg.set_api_key_for_provider(selected_provider, typed_key)
            if selected_provider == cfg.llm_provider:
                cfg.llm_api_key = typed_key
            _persist_config(cfg)
            from client.agent import init_agent
            init_agent.clear()

        if requires_key:
            key_label = f"{preset['name']} API Key"
            placeholder_text = f"Enter {preset['name']} API key..."

            api_key_val = st.text_input(
                key_label,
                value=saved_key,
                type="password",
                placeholder=placeholder_text,
                key=f"sidebar_api_key_input_{selected_provider}",
                help=f"Directly connected to {preset['name']}. Saved locally in config/config.json",
                autocomplete="off",
                on_change=_on_key_change,
            )

            if api_key_val:
                st.caption(f"✓ Connected to **{preset['name']}**")
            else:
                label, link = GUIDES[selected_provider].link
                st.caption(f"⚠️ API key required for **{preset['name']}**. [{label} ↗]({link})")
        else:
            api_key_val = ""
            st.caption(f"✓ **{preset['name']}** runs locally without an API key.")

        # Base URL
        default_url = preset.get("base_url", "")
        if selected_provider == config.llm_provider:
            initial_url = config.llm_base_url if config.llm_base_url else default_url
        else:
            initial_url = default_url

        def _on_base_url_change():
            typed_url = st.session_state.get(f"sidebar_base_url_input_{selected_provider}", "").strip()
            cfg = load_config()
            cfg.llm_base_url = typed_url
            _persist_config(cfg)
            from client.agent import init_agent
            init_agent.clear()

        if selected_provider in ["ollama", "custom"]:
            st.text_input(
                "Base URL",
                value=initial_url,
                placeholder=default_url or "http://localhost:11434/v1",
                key=f"sidebar_base_url_input_{selected_provider}",
                help=f"Endpoint URL for {preset['name']}",
                autocomplete="off",
                on_change=_on_base_url_change,
            )
        else:
            has_custom_url = bool(initial_url and initial_url != default_url)
            with st.expander("Custom Base URL / Proxy", expanded=has_custom_url):
                st.text_input(
                    "Base URL",
                    value=initial_url,
                    placeholder=default_url or "Default official endpoint",
                    key=f"sidebar_base_url_input_{selected_provider}",
                    help="Optional. Leave blank to use default endpoint, or enter custom proxy URL.",
                    autocomplete="off",
                    on_change=_on_base_url_change,
                )

    # --- 2. Model Selection ---
    active_provider = config.llm_provider if config.llm_provider in provider_keys else "openai"
    active_preset = PROVIDER_DEFAULTS[active_provider]
    active_key = config.get_api_key_for_provider(active_provider) or config.llm_api_key
    active_url = config.llm_base_url if config.llm_base_url else active_preset.get("base_url", "")
    active_requires_key = active_preset.get("requires_api_key", False)

    with st.expander("🧠 Model & Parameters", expanded=True):
        st.markdown(f"**Provider:** {active_preset['name']}")

        # Fetch models dynamically for the active provider
        fetched_models = []
        fetch_error = None
        if not active_requires_key or active_key:
            with st.spinner(f"Loading {active_preset['name']} models..."):
                fetched_models, fetch_error = _get_provider_models(
                    active_provider, active_key.strip(), active_url.strip()
                )

        current_configured_model = config.get_model_for_provider(active_provider) or config.llm_model or ""

        def _on_model_change():
            chosen = st.session_state.get(f"sidebar_model_select_{active_provider}")
            if chosen and chosen != "(Custom / Other)":
                cfg = load_config()
                cfg.llm_model = chosen.strip()
                cfg.set_model_for_provider(active_provider, chosen.strip())
                _persist_config(cfg)
                from client.agent import init_agent
                init_agent.clear()

        def _on_custom_model_change():
            custom_val = st.session_state.get(f"sidebar_custom_model_input_{active_provider}", "").strip()
            if custom_val:
                cfg = load_config()
                cfg.llm_model = custom_val
                cfg.set_model_for_provider(active_provider, custom_val)
                _persist_config(cfg)
                from client.agent import init_agent
                init_agent.clear()

        def _on_manual_model_change():
            manual_val = st.session_state.get(f"sidebar_manual_model_input_{active_provider}", "").strip()
            if manual_val:
                cfg = load_config()
                cfg.llm_model = manual_val
                cfg.set_model_for_provider(active_provider, manual_val)
                _persist_config(cfg)
                from client.agent import init_agent
                init_agent.clear()

        if fetched_models:
            # If no model is configured for this provider yet, auto-select the first available text chat model
            if not current_configured_model or current_configured_model not in fetched_models:
                if not current_configured_model:
                    current_configured_model = suggest_model(active_provider, fetched_models)
                    config.llm_model = current_configured_model
                    config.set_model_for_provider(active_provider, current_configured_model)
                    _persist_config(config)
                    from client.agent import init_agent
                    init_agent.clear()

            model_options = fetched_models + ["(Custom / Other)"]
            default_model_idx = (
                model_options.index(current_configured_model)
                if current_configured_model in fetched_models
                else len(model_options) - 1
            )

            with _beside_refresh("btn_refresh_models_config"):
                chosen_model_option = st.selectbox(
                    "Model",
                    options=model_options,
                    index=default_model_idx,
                    key=f"sidebar_model_select_{active_provider}",
                    on_change=_on_model_change,
                )

            if chosen_model_option == "(Custom / Other)":
                st.text_input(
                    "Custom Model Name",
                    value=current_configured_model if current_configured_model not in fetched_models else "",
                    placeholder="e.g. gpt-4o, llama3.2",
                    key=f"sidebar_custom_model_input_{active_provider}",
                    autocomplete="off",
                    on_change=_on_custom_model_change,
                )
            st.caption(f"✓ {len(fetched_models)} text models available from {active_preset['name']}")
        else:
            if active_requires_key and not active_key:
                st.info(f"Enter {active_preset['name']} API key in Provider Setup to load models.")
            with _beside_refresh("btn_refresh_models_config"):
                st.text_input(
                    "Model",
                    value=current_configured_model,
                    placeholder="Enter model name...",
                    key=f"sidebar_manual_model_input_{active_provider}",
                    autocomplete="off",
                    on_change=_on_manual_model_change,
                )
            st.caption("Using manual model specification")

        if fetch_error:
            st.warning(fetch_error)

        # Custom Instructions Configuration
        custom_instructions = (
            getattr(config, "llm_custom_instructions", None)
            or getattr(config, "llm_system_prompt", "")
        ).strip()
        has_custom = bool(custom_instructions)
        status_text = "Active" if has_custom else "None"
        st.caption(f"Custom Instructions: **{status_text}**")
        if st.button(
            "📝 Custom Instructions",
            key="btn_open_custom_instructions_dialog",
            width="stretch",
            help="Open dialog to set or edit personal guidelines and behavioral rules",
        ):
            _edit_custom_instructions_dialog()

        # Advanced Generation Settings: Temperature
        chosen_active_model = config.llm_model or ""
        is_reasoning = any(chosen_active_model.lower().startswith(p) for p in ("o1", "o3"))
        with st.expander("⚙️ Advanced Parameters", expanded=False):
            st.caption("Fine-tune model generation parameters.")
            if is_reasoning:
                st.info("ℹ️ Temperature is fixed to 1.0 for reasoning models (o1/o3) and cannot be adjusted.")
            else:
                def _apply_temp_and_clear(cfg) -> None:
                    _persist_config(cfg)
                    from client.agent import init_agent
                    init_agent.clear()

                def _on_temp_default_change():
                    use_default = bool(st.session_state.get("sidebar_temperature_default", True))
                    cfg = load_config()
                    if use_default:
                        cfg.llm_temperature = None
                    else:
                        cfg.llm_temperature = float(
                            st.session_state.get("sidebar_temperature_slider", 1.0)
                        )
                    _apply_temp_and_clear(cfg)

                def _on_temp_change():
                    new_temp = st.session_state.get("sidebar_temperature_slider", 1.0)
                    cfg = load_config()
                    cfg.llm_temperature = float(new_temp)
                    _apply_temp_and_clear(cfg)

                use_default_temp = config.llm_temperature is None
                st.checkbox(
                    "Use provider default",
                    value=use_default_temp,
                    key="sidebar_temperature_default",
                    help="When on, temperature is omitted from requests and the provider decides. Turn off to set a custom value.",
                    on_change=_on_temp_default_change,
                )

                st.slider(
                    "Temperature",
                    min_value=0.0,
                    max_value=2.0,
                    value=float(config.llm_temperature if config.llm_temperature is not None else 1.0),
                    step=0.05,
                    help="Controls randomness. Lower = more focused and deterministic, Higher = more creative.",
                    key="sidebar_temperature_slider",
                    disabled=use_default_temp,
                    on_change=_on_temp_change,
                )
                if use_default_temp:
                    st.caption("ℹ️ Using provider default temperature.")
                else:
                    st.caption(f"Custom temperature: **{float(config.llm_temperature):.2f}**")
            if active_provider == "ollama":
                _context_length_input(config.llm_context_length)

    # --- 3. Visual AI (for `inspect_image`) — sibling expander, not nested ---
    vision_enabled_current = bool(getattr(config, "vision_enabled", False))
    vision_provider_saved = (getattr(config, "vision_provider", "") or "").strip()
    if vision_provider_saved not in provider_keys:
        vision_provider_saved = active_provider
    with st.expander("👁️ Visual AI", expanded=vision_enabled_current):
        def _on_image_input_change():
            cfg = load_config()
            cfg.llm_image_input = st.session_state["sidebar_image_input"]
            _persist_config(cfg)

        image_inputs = {"auto": "Automatic", "always": "Always", "never": "Never"}
        image_input = st.selectbox(
            "Show attached images to the chat model",
            options=list(image_inputs),
            index=list(image_inputs).index(config.llm_image_input),
            format_func=image_inputs.get,
            key="sidebar_image_input",
            help="Automatic does it when the model can see images. Choose Always if yours can but isn't recognised.",
            on_change=_on_image_input_change,
        )
        if image_input == "auto" and config.llm_model:
            st.caption({
                True: f"✓ `{config.llm_model}` sees attached images directly.",
                False: f"`{config.llm_model}` can't see images, so it uses `inspect_image`.",
                None: f"Can't tell if `{config.llm_model}` sees images, so it uses `inspect_image`.",
            }[detect_image_support(config)])

        st.markdown("---")
        st.caption("Vision-capable model used by `inspect_image`, for photos the assistant finds on disk and for chat models that can't see images.")

        def _on_vision_toggle():
            cfg = load_config()
            cfg.vision_enabled = bool(st.session_state.get("sidebar_vision_enabled_toggle", False))
            _persist_config(cfg)

        def _on_vision_provider_change():
            cfg = load_config()
            v_prov = st.session_state.get("sidebar_vision_provider_select", active_provider)
            cfg.vision_provider = (v_prov or "").strip()
            _persist_config(cfg)

        def _on_vision_model_select():
            chosen = st.session_state.get(f"sidebar_vision_model_select_{vision_provider_val}")
            if chosen and chosen != "(Custom / Other)":
                cfg = load_config()
                cfg.vision_model = chosen.strip()
                _persist_config(cfg)

        def _on_vision_custom_model_change():
            custom_val = st.session_state.get(f"sidebar_vision_custom_model_input_{vision_provider_val}", "").strip()
            if custom_val:
                cfg = load_config()
                cfg.vision_model = custom_val
                _persist_config(cfg)

        def _on_vision_manual_model_change():
            manual_val = st.session_state.get(f"sidebar_vision_manual_model_input_{vision_provider_val}", "").strip()
            if manual_val:
                cfg = load_config()
                cfg.vision_model = manual_val
                _persist_config(cfg)

        vision_enabled_val = st.toggle(
            "Enable Vision Model",
            value=vision_enabled_current,
            key="sidebar_vision_enabled_toggle",
            help="When enabled, inspect_image will call a vision-capable model for a rich natural-language description of the image.",
            on_change=_on_vision_toggle,
        )

        vision_provider_val = st.selectbox(
            "Vision Provider",
            options=provider_keys,
            index=provider_keys.index(vision_provider_saved),
            format_func=lambda k: PROVIDER_DEFAULTS[k]["name"],
            key="sidebar_vision_provider_select",
            help="Provider used for visual inspection. Uses that provider's saved API key.",
            on_change=_on_vision_provider_change,
        )

        # --- Vision model picker: provider list + custom input (same tactic as main model) ---
        _vision_preset = PROVIDER_DEFAULTS.get(vision_provider_val, {})
        _vision_key = config.get_api_key_for_provider(vision_provider_val)
        _vision_requires_key = _vision_preset.get("requires_api_key", False)
        if vision_provider_val == active_provider:
            _vision_url = active_url
        else:
            _vision_url = _vision_preset.get("base_url", "")

        _fetched_vision_models: list = []
        _vision_fetch_error = None
        if (not _vision_requires_key) or _vision_key:
            with st.spinner(f"Loading {_vision_preset.get('name', vision_provider_val)} models..."):
                _fetched_vision_models, _vision_fetch_error = _get_provider_models(
                    vision_provider_val, (_vision_key or "").strip(), (_vision_url or "").strip(),
                    text_only=False,
                )

        _current_vision_model = (getattr(config, "vision_model", "") or "").strip()

        if _fetched_vision_models:
            _vision_options = _fetched_vision_models + ["(Custom / Other)"]
            _vision_default_idx = (
                _vision_options.index(_current_vision_model)
                if _current_vision_model in _fetched_vision_models
                else len(_vision_options) - 1 if _current_vision_model
                else 0
            )
            with _beside_refresh("btn_refresh_vision_models"):
                _chosen_vision = st.selectbox(
                    "Vision Model",
                    options=_vision_options,
                    index=_vision_default_idx,
                    key=f"sidebar_vision_model_select_{vision_provider_val}",
                    on_change=_on_vision_model_select,
                )
            if _chosen_vision == "(Custom / Other)":
                st.text_input(
                    "Custom Vision Model Name",
                    value=_current_vision_model if _current_vision_model not in _fetched_vision_models else "",
                    placeholder="e.g. gpt-4o, llama3.2",
                    key=f"sidebar_vision_custom_model_input_{vision_provider_val}",
                    autocomplete="off",
                    help="Must be a vision-capable model on the selected vision provider.",
                    on_change=_on_vision_custom_model_change,
                )
            st.caption(f"✓ {len(_fetched_vision_models)} models available from {_vision_preset.get('name', vision_provider_val)}")
        else:
            if _vision_requires_key and not _vision_key:
                st.info(f"Enter {_vision_preset.get('name', vision_provider_val)} API key in Provider Setup to load models.")
            with _beside_refresh("btn_refresh_vision_models"):
                st.text_input(
                    "Vision Model",
                    value=_current_vision_model,
                    placeholder="Enter model name...",
                    key=f"sidebar_vision_manual_model_input_{vision_provider_val}",
                    autocomplete="off",
                    help="Must be a vision-capable model on the selected vision provider.",
                    on_change=_on_vision_manual_model_change,
                )
            st.caption("Using manual model specification")

        if _vision_fetch_error:
            st.warning(_vision_fetch_error)

        if _vision_requires_key and not _vision_key:
            st.caption(f"⚠️ No API key saved for **{_vision_preset.get('name', vision_provider_val)}**. Add it under Provider & Credentials.")
        elif vision_enabled_val:
            st.caption(f"Uses **{_vision_preset.get('name', vision_provider_val)}** provider key.")
        else:
            st.caption("Vision inspection disabled. `inspect_image` uses local SigLIP + EXIF only.")


def _render_media_settings():
    config = load_config()

    if "temp_media_paths" not in st.session_state:
        st.session_state.temp_media_paths = [
            str(p) for p in config.user_media_index_allowed_paths
        ]

    # One-time cleanup of legacy per-row widget keys from the old ambiguous
    # single-form layout (media_path_{i} / exclusion_pattern_{i} / remove_*).
    # Those stale keys could resurrect deleted rows after the refactor.
    for _legacy_key in [k for k in list(st.session_state.keys()) if k.startswith(("media_path_", "exclusion_pattern_", "remove_media_", "remove_exclusion_"))]:
        st.session_state.pop(_legacy_key, None)

    status_map = {
        "success": st.success,
        "error": st.error,
        "warning": st.warning,
        "info": st.info,
    }

    bg_scan = scan_manager.get_status()
    is_media_active = bg_scan.get("task_type") == "media" and bg_scan.get("status") in ("running", "done", "error", "cancelled")
    is_files_active = bg_scan.get("task_type") == "files" and bg_scan.get("status") in ("running", "done", "error", "cancelled")

    has_media_feedback = bool(st.session_state.get("media_feedback")) or is_media_active
    with st.expander("🖼️ Media Index Paths", expanded=has_media_feedback):
        st.caption("Directories scanned and indexed for semantic and visual image search.")

        # --- Step 1: pending list (unsaved edits live here) ---
        # NOTE: intentionally NOT inside any form, so pressing Enter in the
        # Add box below can never trigger a Remove or Save button.
        st.markdown(
            f"**Current paths** ({len(st.session_state.temp_media_paths)})"
        )
        if not st.session_state.temp_media_paths:
            st.caption("No media paths yet. Add one below, then Save.")
        else:
            for i, path in enumerate(list(st.session_state.temp_media_paths)):
                col_path, col_del = st.columns([5, 1], vertical_alignment="center")
                col_path.markdown(f"📁 `{path}`")
                if col_del.button(
                    "✕",
                    key=f"del_media_temp_{i}",
                    help=f"Remove {path} from pending list",
                ):
                    st.session_state.temp_media_paths.pop(i)
                    st.rerun()

        # --- Add: its own form so Enter only adds ---
        st.markdown("**Add a new path**")
        with st.form(key="media_add_form", clear_on_submit=True, border=False):
            new_media_path = st.text_input(
                "New media path",
                placeholder="Paste a directory…",
                key="media_add_input",
                label_visibility="collapsed",
                autocomplete="off",
            )
            add_media_path_button = st.form_submit_button(
                "➕ Add Media Path", width="stretch"
            )
            if add_media_path_button:
                candidate = (new_media_path or "").strip()
                if not candidate:
                    st.warning("Enter a directory path first.")
                elif not os.path.isdir(candidate):
                    st.warning(f"Path '{candidate}' is not a valid directory.")
                else:
                    try:
                        norm_new = str(Path(candidate).expanduser().resolve())
                    except Exception:
                        norm_new = candidate
                    existing_norm = set()
                    for p in st.session_state.temp_media_paths:
                        try:
                            existing_norm.add(str(Path(p).expanduser().resolve()))
                        except Exception:
                            existing_norm.add(p)
                    if norm_new in existing_norm:
                        st.warning(f"Path '{candidate}' is already in the list.")
                    else:
                        st.session_state.temp_media_paths.append(norm_new)
                        st.rerun()

        # --- Persist: single regular button, never a form submit ---
        scan_button = st.button(
            "Save & Scan", key="btn_media_save_scan", width="stretch", type="primary",
            help="Save the pending list above, then start a media scan.",
        )

        if scan_button:
            config.user_media_index_allowed_paths = [
                Path(p) for p in st.session_state.temp_media_paths
            ]
            _persist_config(config)

            valid_paths = [
                str(p)
                for p in config.user_media_index_allowed_paths
                if os.path.isdir(str(p))
            ]
            if not valid_paths:
                st.session_state.media_feedback = {
                    "status": "warning",
                    "message": "No valid media paths to scan.",
                }
                st.session_state.pop("temp_media_paths", None)
                st.rerun()

            if scan_manager.is_running():
                st.warning("⚠️ A scan is already running in the background.")
            else:
                scan_manager.start_scan("media", valid_paths, prune=True)
                st.session_state.pop("temp_media_paths", None)
                st.rerun()

        _render_scan_progress("media")

        if st.session_state.media_feedback:
            fb = st.session_state.media_feedback
            status_map.get(fb.get("status", "info"), st.info)(fb.get("message", ""))
            st.button(
                "OK", key="dismiss_media_feedback", on_click=_dismiss_media_feedback
            )

    with st.expander("📂 Allowed Paths", expanded=is_files_active):
        st.caption("Folders the AI agent can inspect and operate on.")

        user_paths = [str(p) for p in config.user_allowed_paths]

        if user_paths:
            for i, path in enumerate(user_paths):
                col_path, col_del = st.columns([5, 1], vertical_alignment="center")
                col_path.markdown(f"📁 `{path}`")
                if col_del.button("✕", key=f"del_allowed_{i}", help=f"Remove {path}"):
                    config.user_allowed_paths = [
                        p for p in config.user_allowed_paths if str(p) != path
                    ]
                    _persist_config(config)
                    st.rerun()

        # Dedicated Add form so Enter ONLY means Add (never Scan).
        with st.form(key="allowed_add_form", clear_on_submit=True, border=False):
            new_path = st.text_input(
                "Add folder",
                placeholder="Paste a folder path…",
                key="sidebar_add_allowed_path",
                label_visibility="collapsed",
                autocomplete="off",
            )
            add_submitted = st.form_submit_button(
                "➕ Add Path", key="btn_add_allowed_path", width="stretch"
            )
            if add_submitted:
                new_path_val = new_path.strip() if new_path else ""
                if not new_path_val:
                    st.toast("Enter a path first.")
                elif not os.path.isdir(new_path_val):
                    st.toast(f"Path does not exist or is not a directory: {new_path_val}")
                else:
                    resolved_new = str(Path(new_path_val).expanduser().resolve())
                    current = set()
                    for p in config.user_allowed_paths:
                        try:
                            current.add(str(Path(str(p)).expanduser().resolve()))
                        except Exception:
                            current.add(str(p))
                    if resolved_new in current:
                        st.toast("Path already added.")
                    else:
                        config.user_allowed_paths.append(Path(resolved_new))
                        _persist_config(config)
                        st.rerun()

        if st.button("🔄 Scan Files", key="btn_scan_allowed", width="stretch", type="primary",
                     help="Scan all allowed folders."):
            valid = [str(p) for p in config.allowed_paths if os.path.isdir(str(p)) and p not in (WEB_CACHE_DIR, ATTACHMENTS_DIR)]
            if not valid:
                st.toast("No valid directories to scan.")
            elif scan_manager.is_running():
                st.toast("A scan is already running.")
            else:
                scan_manager.start_scan("files", valid, prune=True)
                st.rerun()

        _render_scan_progress("files")

    with st.expander("🚫 Excluded Names", expanded=False):
        st.caption("Files and folders to skip. Used from the next scan on.")
        st.multiselect(
            "Skip these names",
            options=config.user_exclusion_paths,
            default=config.user_exclusion_paths,
            key="excluded_names",
            accept_new_options=True,
            placeholder="Type a name and press Enter",
            help=(
                "`backup` skips every file or folder with exactly that name.\n\n"
                "`*.log` skips names that end in .log.\n\n"
                "`temp_*` skips names that start with temp_."
            ),
            on_change=_save_excluded_names,
        )
        with st.expander(f"{len(DEFAULT_EXCLUSIONS)} names are always skipped"):
            st.markdown(" ".join(f"`{name}`" for name in sorted(DEFAULT_EXCLUSIONS, key=str.lower)))

    render_other_devices()

    with st.expander("📤 Export Image Metadata (CSV)", expanded=False):
        st.caption("Download the entire indexed images database (path, EXIF, GPS, location) as CSV. Exports stream in chunks, so any size is safe.")
        try:
            from utils import database as _db
            with _db.db.cursor() as _cur:
                _cur.execute("SELECT COUNT(*) FROM images")
                _total_images = _cur.fetchone()[0]
            st.caption(f"Indexed images: **{_total_images}**")
        except Exception:
            pass

        f_make = st.text_input("Filter: camera make", key="export_filter_make", placeholder="e.g. Canon (blank = all)", autocomplete="off")
        f_model = st.text_input("Filter: camera model", key="export_filter_model", placeholder="e.g. EOS (blank = all)", autocomplete="off")
        f_country = st.text_input("Filter: country", key="export_filter_country", placeholder="blank = all", autocomplete="off")
        f_city = st.text_input("Filter: city", key="export_filter_city", placeholder="blank = all", autocomplete="off")
        f_gps = st.selectbox(
            "GPS filter",
            options=["All", "With GPS only", "Without GPS only"],
            key="export_filter_gps",
        )
        f_limit_on = st.checkbox("Limit rows", value=False, key="export_limit_on", help="Off = export all matching rows.")
        f_limit = None
        if f_limit_on:
            f_limit = st.number_input("Max rows", min_value=1, value=10000, step=1000, key="export_limit")

        # Live matching-row count for the current filters (cheap COUNT query).
        try:
            from utils.metadata_export import count_images_metadata as _count_meta
            _gps_preview = None
            if f_gps == "With GPS only":
                _gps_preview = True
            elif f_gps == "Without GPS only":
                _gps_preview = False
            _match_count = _count_meta(
                make=(f_make or "").strip() or None,
                model=(f_model or "").strip() or None,
                country=(f_country or "").strip() or None,
                city=(f_city or "").strip() or None,
                has_gps=_gps_preview,
            )
            _shown = min(_match_count, int(f_limit)) if f_limit_on and f_limit else _match_count
            st.caption(f"Matching rows: **{_shown}**" + (" (limited)" if f_limit_on and f_limit and _match_count > int(f_limit) else ""))
        except Exception:
            pass

        if st.button("Generate CSV", key="btn_generate_images_csv", width="stretch"):
            import tempfile as _tf
            from utils.metadata_export import export_images_metadata_to_path as _export_to_path
            _gps = None
            if f_gps == "With GPS only":
                _gps = True
            elif f_gps == "Without GPS only":
                _gps = False
            _limit = int(f_limit) if f_limit_on and f_limit else None
            _tmp_path = None
            try:
                _fd, _tmp_path = _tf.mkstemp(suffix=".csv", prefix="images_metadata_")
                import os as _os
                _os.close(_fd)
                _prog = st.progress(0.0, text="Starting export...")
                def _cb(done, total):
                    try:
                        if total:
                            _prog.progress(min(float(done) / float(total), 1.0), text=f"Exporting... {done}/{total} rows")
                        else:
                            _prog.progress(0.0, text=f"Exporting... {done} rows")
                    except Exception:
                        pass
                _res = _export_to_path(
                    _tmp_path,
                    make=(f_make or "").strip() or None,
                    model=(f_model or "").strip() or None,
                    country=(f_country or "").strip() or None,
                    city=(f_city or "").strip() or None,
                    has_gps=_gps,
                    limit=_limit,
                    progress_callback=_cb,
                )
                _prog.empty()
                # Keep only the file path in session state (not the CSV text)
                # so huge exports don't duplicate memory.
                _old = st.session_state.pop("images_csv_path", None)
                if _old and _old != _res["path"]:
                    try:
                        import os as _os2
                        _os2.unlink(_old)
                    except Exception:
                        pass
                st.session_state["images_csv_path"] = _res["path"]
                st.session_state["images_csv_count"] = _res["row_count"]
                st.rerun()
            except Exception as e:
                try:
                    _prog.empty()
                except Exception:
                    pass
                try:
                    if _tmp_path:
                        import os as _os3
                        _os3.unlink(_tmp_path)
                except Exception:
                    pass
                st.error(f"❌ Export failed: {e}")

        _csv_path = st.session_state.get("images_csv_path")
        _csv_count = st.session_state.get("images_csv_count", 0)
        if _csv_path:
            try:
                import os as _os4
                _size = _os4.path.getsize(_csv_path)
                st.success(f"Ready: {_csv_count} row(s), {_size / 1024:.0f} KB.")
                if _size > 200 * 1024 * 1024:
                    st.warning("File is over 200 MB — downloading may use lots of memory. Consider narrowing the filters.")
                with open(_csv_path, "rb") as _fh:
                    st.download_button(
                        f"⬇️ Download images_metadata ({_csv_count} rows).csv",
                        data=_fh.read(),
                        file_name="images_metadata.csv",
                        mime="text/csv",
                        key="btn_download_images_csv",
                        width="stretch",
                    )
            except Exception as e:
                st.error(f"❌ Export file unavailable, please regenerate: {e}")
                st.session_state.pop("images_csv_path", None)



