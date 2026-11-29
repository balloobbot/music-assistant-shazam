# Music Assistant with the Shazam now-playing provider baked in.
#
# Community providers normally install from the catalog index; until this one is
# listed, this image puts it in the server's own providers package. Rebuild after
# every Music Assistant upgrade, and pin the base tag instead of tracking beta.
ARG BASE=ghcr.io/music-assistant/server:beta
FROM ${BASE}

# shazamio is a declared provider requirement, but the community dependency
# resolver never sees a provider that was copied in by hand. The image keeps its
# interpreter in a uv-managed venv, which has no pip of its own.
RUN /app/venv/bin/uv pip install --python /app/venv/bin/python --no-cache \
        shazamio==0.9.0

COPY shazam_nowplaying \
     /app/venv/lib/python3.14/site-packages/music_assistant/providers/shazam_nowplaying

# A provider copied in by hand is loaded as built-in, and the server reads
# strings.json only for community providers; merge the texts into its own English
# bundle so the settings page shows labels and descriptions instead of keys.
COPY docker/merge_strings.py /tmp/merge_strings.py
RUN /app/venv/bin/python /tmp/merge_strings.py \
        /app/venv/lib/python3.14/site-packages/music_assistant/providers/shazam_nowplaying \
        /app/venv/lib/python3.14/site-packages/music_assistant/translations/en.json \
        shazam_nowplaying \
    && rm /tmp/merge_strings.py
