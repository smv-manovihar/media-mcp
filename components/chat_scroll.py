"""
Where the page is scrolled to: at the latest message, until the user scrolls up.
Also turns the arrows of sections, which needs a script on the page as well.

Streamlit has this too, for a chat box that isn't in `st.bottom`. But it glides
through the whole chat every time another one is opened, and pulls the user back
down when they scroll while something is still being added to the page.
"""
from typing import Optional

import streamlit as st

_JS = """
const CLOSE = 2;  // Pixels. Browsers can stop a little before the end.
const JUST_NOW = 1000;  // Milliseconds. A touch or key goes on scrolling for a while.

// Streamlit swaps the arrow of a section for another one, so it jumps. This turns it.
function turnArrow(event) {
    const section = event.target.closest?.('summary');
    if (!section || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const find = () => [...section.querySelectorAll('[data-testid="stIconMaterial"]')]
        .find((icon) => icon.textContent.startsWith('keyboard_arrow_'));
    const before = find()?.textContent;
    let tries = before ? 30 : 0;  // A section with an icon of its own has no arrow.
    const look = () => {
        const arrow = find();
        if (arrow && arrow.textContent !== before) {
            const from = arrow.textContent.endsWith('down') ? -90 : 90;
            arrow.animate([{ transform: `rotate(${from}deg)` }, { transform: 'none' }], { duration: 200, easing: 'ease' });
        } else if (tries-- > 0) requestAnimationFrame(look);
    };
    look();
}

function follow(main, chat, following) {
    const state = { main, chat, following };
    const stop = new AbortController();
    const listen = (target, type, action) =>
        target.addEventListener(type, action, { capture: true, passive: true, signal: stop.signal });
    let last = main.scrollTop;
    let used = -Infinity;

    const atEnd = () => main.scrollHeight - main.clientHeight - main.scrollTop <= CLOSE;
    state.toEnd = () => {
        if (!state.following) return;
        main.scrollTop = main.scrollHeight;
        last = main.scrollTop;
    };

    // The size changes before the page is painted, so there is no visible jump.
    const sizes = new ResizeObserver(state.toEnd);
    state.watch = () => [main, ...main.children].forEach((element) => sizes.observe(element));
    state.stop = () => {
        stop.abort();
        sizes.disconnect();
    };

    // Scrolling on from the last chat doesn't count for the next one, still hidden.
    const hidden = () => getComputedStyle(main.firstElementChild).opacity === '0';
    const use = () => { if (!hidden()) used = performance.now(); };
    for (const type of ['touchmove', 'pointerdown', 'keydown']) listen(main, type, use);
    listen(main, 'wheel', (event) => {
        use();
        if (event.deltaY < 0 && main.scrollTop > 0 && !hidden()) state.following = false;
    });
    listen(main, 'scroll', (event) => {
        if (event.target !== main) return;
        // The browser also scrolls up by itself, when the page gets shorter.
        const up = main.scrollTop < last && performance.now() - used < JUST_NOW;
        if (atEnd()) state.following = true;
        else if (up) state.following = false;
        last = main.scrollTop;
    });

    listen(main, 'click', (event) => {
        // Keep what the user opens in view, instead of going to the end of it.
        if (event.target.closest('summary')) state.following = false;
        if (event.target.closest('[data-testid="stChatInputSubmitButton"], .st-key-retry_answer, .st-key-retry_from_start')) sent();
    });
    listen(main, 'keydown', (event) => {
        const send = event.key === 'Enter' && !event.shiftKey && !event.isComposing;
        if (send && event.target.closest('[data-testid="stChatInput"]')) sent();
    });
    listen(document, 'click', turnArrow);
    const sent = () => state.open(true);
    state.open = (toEnd) => {
        used = -Infinity;
        state.following = toEnd;
        state.toEnd();
    };
    return state;
}

export default function ({ data, parentElement }) {
    const main = document.getElementById('stMain');
    if (!main) return;
    let state = parentElement.follow;
    const opened = !state || state.chat !== data.chat;
    if (!state || state.main !== main || state.stopped) {
        state?.stop();
        state = follow(main, data.chat, state?.following ?? true);
        parentElement.follow = state;
    }
    if (opened) {
        state.chat = data.chat;
        state.open(Boolean(data.chat));  // Without messages, the start is what to read.
    }
    state.watch();
    state.toEnd();
    return () => {
        state.stop();
        state.stopped = true;
    };
}
"""

_component = st.components.v2.component("mediamcp_chat_scroll", html="<span></span>", js=_JS)

# If something goes wrong in between, the page still shows up after a moment.
_HIDDEN = """<style>
[data-testid="stMainBlockContainer"] { animation: mediamcp-wait 2s step-end; }
@keyframes mediamcp-wait { from { opacity: 0; } to { opacity: 1; } }
</style>"""


def follow_chat(chat_id: Optional[str]) -> None:
    """Stay at the latest message. `chat_id` is None when there are no messages."""
    with st.container(key="chat_scroll"):
        _component(key="chat_scroll_state", data={"chat": chat_id})


def hide_page(spot) -> None:
    """Hide the page until `spot` is emptied, so that messages don't rush past."""
    spot.markdown(_HIDDEN, unsafe_allow_html=True)
