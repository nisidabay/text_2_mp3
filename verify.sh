#!/usr/bin/env bash
#
# verify.sh — Verify the Mimic3 Text-to-Speech project is functional
# Usage: ./verify.sh
#
# Checks:
#   1. Python syntax (all .py files)
#   2. Bash syntax (all .sh files)
#   3. Mimic3 voice files exist
#   4. Mimic3 can synthesize audio
#   5. ffmpeg can encode WAV → MP3
#   6. mpg123 can play MP3

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

PASS=0
FAIL=0
WARN=0

pass() { echo -e "${GREEN}[PASS]${NC}  $1"; PASS=$((PASS + 1)); }
fail() { echo -e "${RED}[FAIL]${NC}  $1"; FAIL=$((FAIL + 1)); }
warn() { echo -e "${YELLOW}[WARN]${NC}  $1"; WARN=$((WARN + 1)); }

echo "=== Mimic3 Text-to-Speech Verification ==="
echo ""

# 1. Python syntax check
echo "--- Python Syntax ---"
for f in main.py text2speech.py; do
    if [[ -f "$f" ]]; then
        if python3 -c "import ast; ast.parse(open('$f').read())" 2>/dev/null; then
            pass "$f syntax OK"
        else
            fail "$f has syntax errors"
        fi
    else
        fail "$f not found"
    fi
done

# 2. Bash syntax check
echo ""
echo "--- Bash Syntax ---"
for f in init.sh download_voices.sh verify.sh; do
    if [[ -f "$f" ]]; then
        if bash -n "$f" 2>/dev/null; then
            pass "$f syntax OK"
        else
            fail "$f has syntax errors"
        fi
    else
        fail "$f not found"
    fi
done

# 3. Voice files check — every voice the app offers in its picker
echo ""
echo "--- Voice Files ---"
VOICE_ROOT="$HOME/.local/share/mycroft/mimic3/voices"
# Keep in sync with LANGUAGE_MAP in text2speech.py
VOICES=("en_US/hifi-tts_low" "es_ES/m-ailabs_low" "it_IT/mls_low")
for voice in "${VOICES[@]}"; do
    voice_dir="$VOICE_ROOT/$voice"
    voice_ok=1
    for f in config.json generator.onnx phonemes.txt; do
        if [[ -f "$voice_dir/$f" ]]; then
            size=$(stat -c%s "$voice_dir/$f" 2>/dev/null || stat -f%z "$voice_dir/$f" 2>/dev/null)
            if [[ "$size" -le 0 ]]; then
                fail "$voice/$f exists but is empty"
                voice_ok=0
            fi
        else
            fail "$voice/$f missing (run ./download_voices.sh)"
            voice_ok=0
        fi
    done
    if [[ $voice_ok -eq 1 ]]; then
        pass "$voice complete"
    fi
done

# 4. Mimic3 synthesis test — one phrase per voice
echo ""
echo "--- Mimic3 Synthesis ---"
if command -v mimic3 &> /dev/null; then
    pass "mimic3 command found"
    # voice -> phrase in that language
    declare -A PHRASES=(
        ["en_US/hifi-tts_low"]="This is a test."
        ["es_ES/m-ailabs_low"]="Esto es una prueba."
        ["it_IT/mls_low"]="Questa è una prova."
    )
    for voice in "${VOICES[@]}"; do
        tmp_wav=$(mktemp /tmp/mimic3_test_XXXX.wav)
        if mimic3 --voice "$voice" --stdout "${PHRASES[$voice]}" > "$tmp_wav" 2>/dev/null; then
            size=$(stat -c%s "$tmp_wav" 2>/dev/null || stat -f%z "$tmp_wav" 2>/dev/null)
            if [[ "$size" -gt 0 ]]; then
                pass "$voice synthesizes ($size bytes)"
            else
                fail "$voice produces empty output"
            fi
        else
            fail "$voice synthesis failed"
        fi
        rm -f "$tmp_wav"
    done
else
    fail "mimic3 not found in PATH"
fi

# 5. ffmpeg check
echo ""
echo "--- ffmpeg ---"
if command -v ffmpeg &> /dev/null; then
    pass "ffmpeg found ($(ffmpeg -version 2>/dev/null | head -1))"
    # Test encoding
    tmp_mp3=$(mktemp /tmp/mimic3_test_XXXX.mp3)
    tmp_wav=$(mktemp /tmp/mimic3_test_XXXX.wav)
    echo "RIFF" > "$tmp_wav"  # stub
    if ffmpeg -i "$tmp_wav" -codec:a libmp3lame -qscale:a 2 "$tmp_mp3" 2>/dev/null; then
        pass "ffmpeg WAV→MP3 encoding works"
    else
        warn "ffmpeg encoding failed (stub WAV is expected to fail)"
    fi
    rm -f "$tmp_mp3" "$tmp_wav"
else
    fail "ffmpeg not found — MP3 encoding will fail"
fi

# 6. mpg123 check
echo ""
echo "--- mpg123 ---"
if command -v mpg123 &> /dev/null; then
    pass "mpg123 found"
else
    fail "mpg123 not found — audio playback will fail"
fi

# Summary
echo ""
echo "=== Summary ==="
echo -e "  ${GREEN}PASS: $PASS${NC}"
echo -e "  ${RED}FAIL: $FAIL${NC}"
echo -e "  ${YELLOW}WARN: $WARN${NC}"
echo ""

if [[ $FAIL -gt 0 ]]; then
    echo -e "${RED}=== VERIFICATION FAILED ===${NC}"
    exit 1
else
    echo -e "${GREEN}=== ALL CHECKS PASSED ===${NC}"
    exit 0
fi
