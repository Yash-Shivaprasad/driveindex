#!/bin/bash
set -e

cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
    echo "Virtual environment not found. Creating .venv and installing dependencies..."
    python3 -m venv .venv
    .venv/bin/pip install -e ".[media,dev]"
fi

source .venv/bin/activate

echo "Starting driveindex watch (No Ollama / metadata-only mode)..."
echo "Attach an external drive to index it automatically. Press Ctrl+C to stop."
echo ""

driveindex watch --no-llm
