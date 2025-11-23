#!/bin/bash
# run_host.sh
# Wrapper to run the LRDXR host safely.

# Directory of this script
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"



# Activate venv if it exists
if [ -d "$DIR/../.venv" ]; then
    source "$DIR/../.venv/bin/activate"
fi

# Run the streamer
python3 "$DIR/streamer.py" "$@"
