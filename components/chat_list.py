"""
The list of chats in the sidebar, as one component.

As separate Streamlit buttons, every row was replaced on its own whenever a chat
was added, renamed or removed, so for a moment rows showed twice and jumped.
"""
from typing import Any, Callable, Dict, List

import streamlit as st

from client.chat_names import MAX_NAME

_CSS = """
.row {
    display: flex;
    gap: 0.25rem;
    margin-bottom: 0.4rem;
}
button, input {
    height: 2.35rem;
    box-sizing: border-box;
    border-radius: 8px;
    border: 1px solid color-mix(in srgb, var(--st-text-color) 16%, transparent);
    background: color-mix(in srgb, var(--st-text-color) 4%, transparent);
    color: var(--st-text-color);
    font: inherit;
    font-size: 0.85rem;
}
button {
    cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease;
}
.row:hover button {
    background: color-mix(in srgb, var(--st-text-color) 9%, transparent);
}
.row button:hover {
    border-color: color-mix(in srgb, var(--st-text-color) 35%, transparent);
}
button:focus-visible, input:focus-visible {
    outline: 2px solid var(--st-primary-color);
    outline-offset: 1px;
}
.open, input {
    flex: 1;
    min-width: 0;
    padding: 0 0.65rem;
    text-align: left;
}
.open {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}
.row .icon {
    flex: 0 0 2.35rem;
    padding: 0;
    font-size: 1rem;
}
.row .delete:hover {
    background: rgba(239, 68, 68, 0.18);
    border-color: rgba(239, 68, 68, 0.45);
}
.row.active .open {
    background: var(--st-primary-color);
    border-color: transparent;
    color: white;
}
.row.naming .open {
    animation: naming 1.2s ease-in-out infinite alternate;
}
@keyframes naming {
    to { opacity: 0.55; }
}
"""

_JS = """
function newRow(list, id) {
    const row = document.createElement('div');
    row.className = 'row';
    row.dataset.id = id;
    const send = (type, name) => list.send({ type, id, name });

    const button = (className, text, title, onclick) => {
        const element = document.createElement('button');
        element.type = 'button';
        element.className = className;
        element.textContent = text;
        if (title) {
            element.title = title;
            element.setAttribute('aria-label', title);
        }
        element.onclick = onclick;
        return element;
    };

    const open = button('open', '', '', () => {
        if (row.classList.contains('active')) return;
        for (const other of list.children) other.classList.toggle('active', other === row);
        send('open');
    });
    const edit = button('icon', '✏️', 'Rename', () => {
        const input = document.createElement('input');
        input.value = row.chat.name;
        input.maxLength = list.maxName;
        input.setAttribute('aria-label', 'Chat name');

        const close = (type, name) => {
            if (!row.editing) return;
            row.editing = false;
            if (type) send(type, name);
            row.show();
        };
        const save = () => {
            const name = input.value.trim().replace(/\\s+/g, ' ');
            const changed = name && name !== row.chat.name;
            if (changed) row.chat.name = name;
            close(changed && 'rename', name);
        };
        input.onkeydown = (event) => {
            event.stopPropagation();  // Letters are shortcuts for Streamlit.
            if (event.key === 'Enter' && !event.isComposing) save();
            if (event.key === 'Escape') close();
        };
        row.onfocusout = (event) => {
            const left = !row.contains(event.relatedTarget) && document.hasFocus();
            if (left && !list.moving) save();
        };
        const suggest = button('icon', '✨', 'Let the AI name it', () => {
            row.chat.naming = true;
            close('suggest');
        });
        row.editing = true;
        // Save goes where Rename was, so that a double click changes nothing.
        row.replaceChildren(input, button('icon', '✔️', 'Save', save), suggest);
        input.focus();
        input.select();
    });
    const remove = button('icon delete', '🗑️', 'Delete', () => {
        row.remove();
        send('delete');
    });

    row.show = () => {
        const { name, active, naming, details } = row.chat;
        row.classList.toggle('active', active);
        row.classList.toggle('naming', naming);
        if (row.editing) return;  // The user is still typing.
        open.textContent = name;
        open.title = `${name}\\n${details}`;
        open.toggleAttribute('aria-current', active);
        if (open.parentElement !== row) row.replaceChildren(open, edit, remove);
    };
    return row;
}

export default function ({ data, parentElement, setTriggerValue }) {
    const list = parentElement.querySelector('.chats');
    list.send = (action) => setTriggerValue('action', action);
    list.maxName = data.max_name;

    const rows = new Map([...list.children].map((row) => [row.dataset.id, row]));
    const wanted = new Set(data.chats.map((chat) => chat.id));
    for (const [id, row] of rows) if (!wanted.has(id)) row.remove();

    list.moving = true;
    data.chats.forEach((chat, position) => {
        const row = rows.get(chat.id) || newRow(list, chat.id);
        row.chat = chat;
        row.show();
        if (list.children[position] !== row) {
            list.insertBefore(row, list.children[position] || null);
            if (row.editing) row.querySelector('input').focus();
        }
    });
    list.moving = false;
}
"""

_component = st.components.v2.component(
    "mediamcp_chat_list", html='<div class="chats"></div>', css=_CSS, js=_JS
)


def chat_list(chats: List[Dict[str, Any]], on_action: Callable[[Dict[str, Any]], None]) -> None:
    """
    Show the chats: each has id, name, active, naming and details. `on_action`
    gets {"type": "open" | "rename" | "suggest" | "delete", "id": …, "name": …}.
    """

    def changed():
        action = st.session_state.chat_list.action
        if action:
            on_action(dict(action))

    _component(
        key="chat_list", data={"chats": chats, "max_name": MAX_NAME}, on_action_change=changed
    )
