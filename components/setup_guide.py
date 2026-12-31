"""What the chat page shows until there is an AI model that can answer."""
from itertools import groupby

import streamlit as st

from client.agent import init_agent
from config import key_store
from config.provider_setup import GUIDES, ProviderGuide, SetupError, connect
from config.settings import PROVIDER_DEFAULTS, resolve_api_key


def render_setup_guide(config, missing: str) -> None:
    """Help the user pick a provider. `missing` is what missing_setup() found."""
    with st.container(key="setup_guide"):
        st.subheader("Connect an AI model to start")
        if missing == "model" and config.llm_provider in PROVIDER_DEFAULTS:
            name = PROVIDER_DEFAULTS[config.llm_provider]["name"]
            st.markdown(f"**{name}** has no model selected yet. Choose one under **🧠 AI**, or connect below.")
        else:
            st.markdown("MediaMCP needs one to answer you. Pick any of these; you can switch later under **🧠 AI**.")

        only_model = missing == "model" and config.llm_provider in GUIDES
        opened = config.llm_provider if only_model else next(iter(GUIDES))
        for group, guides in groupby(GUIDES.values(), key=lambda guide: guide.group):
            st.markdown(f"**{group}**")
            for guide in guides:
                with st.expander(f"{guide.name} · {guide.cost}", expanded=guide.id == opened, key=f"setup_{guide.id}"):
                    _render_guide(config, guide)


def _render_guide(config, guide: ProviderGuide) -> None:
    st.markdown(guide.about)
    # Indented, so that a command stays part of its step.
    steps = (step.replace("\n", "\n   ") for step in guide.steps)
    st.markdown("\n".join(f"{number}. {step}" for number, step in enumerate(steps, start=1)))

    st.link_button(f"{guide.link[0]} ↗", guide.link[1])
    with st.form(f"setup_form_{guide.id}", border=False):
        key = ""
        if PROVIDER_DEFAULTS[guide.id]["requires_api_key"]:
            saved = bool(resolve_api_key(config, guide.id))
            if not saved and guide.id in config.locked_keys:
                st.warning(key_store.UNREADABLE)
            key = st.text_input(
                f"{guide.name} API key", type="password", autocomplete="off",
                placeholder="Leave empty to use your saved key" if saved else "Paste your key here",
                help="Saved only on this computer, in config/config.json.",
            )
        if st.form_submit_button("Connect", type="primary"):
            try:
                with st.spinner("Connecting…"):
                    model = connect(guide.id, key)
            except SetupError as problem:
                st.error(str(problem))
                return
            init_agent.clear()
            st.toast(f"Connected. Using {model}.", icon="✅")
            st.rerun()
