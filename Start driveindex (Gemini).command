#!/bin/bash
set -e

cd "$(dirname "$0")"

KEY_FILE="$HOME/.driveindex/gemini_api_key"

if [ ! -d ".venv" ]; then
    echo "Virtual environment not found. Creating .venv and installing dependencies..."
    python3 -m venv .venv
    .venv/bin/pip install -e ".[media,dev]"
fi

source .venv/bin/activate

# Asks for the key until something is pasted, then saves it for next time.
ask_key() {
    echo ""
    echo "Paste your Gemini API key and press Enter."
    echo "Get one at https://aistudio.google.com/apikey . It is saved to $KEY_FILE."
    while true; do
        read -r -s -p "Gemini API key: " key
        echo ""
        if [ -n "$key" ]; then
            break
        fi
        echo "Nothing was entered. Try again."
    done
    mkdir -p "$(dirname "$KEY_FILE")"
    (umask 077 && printf '%s\n' "$key" > "$KEY_FILE")
    unset key
    echo "Key saved."
}

# Checks the saved key. If Gemini rejects it, asks for a new one and checks again.
ensure_valid_key() {
    if [ ! -s "$KEY_FILE" ] && [ -z "$GEMINI_API_KEY" ]; then
        ask_key
    fi
    while true; do
        driveindex gemini-check && return 0
        code=$?
        if [ "$code" -eq 3 ]; then
            echo "The saved Gemini key was rejected. Please paste a working one."
            ask_key
            continue
        fi
        echo "Gemini could not be checked (see the message above). Exiting."
        exit "$code"
    done
}

while true; do
    ensure_valid_key

    echo "Starting driveindex watch (Gemini backend, model from config)..."
    echo "Attach an external drive to index it automatically. Press Ctrl+C to stop."
    echo ""

    set +e
    driveindex watch --backend gemini
    code=$?
    set -e

    # 3 means Gemini rejected the key partway through a scan: ask again and resume.
    if [ "$code" -eq 3 ]; then
        echo "Gemini rejected the key while indexing. Please paste a working one."
        ask_key
        continue
    fi
    exit "$code"
done
