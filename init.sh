#!/usr/bin/env bash
#
# init.sh — Initialize the Mimic3 Text-to-Speech project
# Usage: ./init.sh
#
# This script automates the entire setup:
#   1. Installs pyenv (if missing)
#   2. Installs Python 3.10 (if missing)
#   3. Creates a virtual environment
#   4. Installs Python dependencies
#   5. Downloads Mimic3 voice files
#   6. Checks for system dependencies (ffmpeg, mpg123)

set -euo pipefail

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

info() { echo -e "${GREEN}[INFO]${NC}  $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC}  $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; }

# Verify we're on Arch Linux (the only supported platform)
detect_os() {
    if [[ "$OSTYPE" != "linux-gnu"* ]] || ! command -v pacman &> /dev/null; then
        error "This script only supports Arch Linux."
        exit 1
    fi
}

detect_os

# Check if a command exists
command_exists() {
    command -v "$1" &> /dev/null
}

# Install pyenv if missing
install_pyenv() {
    if command_exists pyenv; then
        info "pyenv is already installed: $(which pyenv)"
        return 0
    fi

    info "Installing pyenv..."
    sudo pacman -S --noconfirm pyenv

    # Configure pyenv in shell
    local shell_rc="$HOME/.zshrc"
    if [[ ! -f "$shell_rc" ]] || ! grep -q "PYENV_ROOT" "$shell_rc" 2> /dev/null; then
        shell_rc="$HOME/.bashrc"
        if [[ ! -f "$shell_rc" ]] || ! grep -q "PYENV_ROOT" "$shell_rc" 2> /dev/null; then
            shell_rc="$HOME/.bash_profile"
        fi
    fi

    if ! grep -q "PYENV_ROOT" "$shell_rc" 2> /dev/null; then
        cat >> "$shell_rc" << 'EOF'

# pyenv
export PYENV_ROOT="$HOME/.pyenv"
export PATH="$PYENV_ROOT/bin:$PATH"
eval "$(pyenv init -)"
EOF
        info "Added pyenv config to $shell_rc"
        info "Run 'source $shell_rc' to activate it in your current shell"
    fi
}

# Install Python 3.10 if missing
install_python() {
    if pyenv versions | grep -q "3.10.0"; then
        info "Python 3.10.0 is already installed via pyenv"
        return 0
    fi

    info "Installing Python 3.10.0 via pyenv..."
    pyenv install 3.10.0
    # Use pyenv local so this only affects the project directory
    pyenv local 3.10.0
    info "Python 3.10.0 installed successfully"
}

# Create virtual environment
create_venv() {
    if [[ -d "env" ]]; then
        info "Virtual environment already exists at ./env"
        return 0
    fi

    info "Creating virtual environment..."
    python3 -m venv env
    info "Virtual environment created at ./env"
}

# Install Python dependencies
install_dependencies() {
    if [[ -f "env/bin/activate" ]]; then
        info "Activating virtual environment..."
        # shellcheck disable=SC1091
        source env/bin/activate
    fi

    if pip show -q mycroft-mimic3-tts 2> /dev/null \
        && pip show -q ttkbootstrap 2> /dev/null; then
        info "All Python dependencies are already installed"
        return 0
    fi

    info "Installing Python dependencies..."
    pip install -r requirements.txt
    info "Python dependencies installed"
}

# Download voice files (all languages offered in the picker)
download_voices() {
    # download_voices.sh verifies checksums and skips voices that are
    # already installed, so invoking it unconditionally is safe and
    # self-healing.
    info "Installing Mimic3 voices (en_US, es_ES, it_IT)..."
    if ./download_voices.sh; then
        info "Voices installed under $HOME/.local/share/mycroft/mimic3/voices"
    else
        warn "Some voices failed to install; the app will only offer the working ones."
        return 1
    fi
}

# Check system dependencies
check_system_deps() {
    local missing=()

    if ! command_exists ffmpeg; then
        missing+=("ffmpeg")
    fi

    if ! command_exists mpg123; then
        missing+=("mpg123")
    fi

    if [[ ${#missing[@]} -gt 0 ]]; then
        warn "Missing system dependencies: ${missing[*]}"
        echo "   Install with: sudo pacman -S ${missing[*]}"
        return 1
    fi

    info "System dependencies OK: ffmpeg, mpg123"
    return 0
}

# Main
main() {
    info "=== Mimic3 Text-to-Speech Setup ==="
    echo ""

    # Step 1: pyenv
    info "Step 1/6: Checking pyenv..."
    install_pyenv || {
        error "Failed to install pyenv. Please install it manually and re-run."
        exit 1
    }
    echo ""

    # Step 2: Python 3.10
    info "Step 2/6: Checking Python 3.10..."
    install_python || {
        error "Failed to install Python 3.10. Please install it manually and re-run."
        exit 1
    }
    echo ""

    # Step 3: Virtual environment
    info "Step 3/6: Setting up virtual environment..."
    create_venv
    echo ""

    # Step 4: Python dependencies
    info "Step 4/6: Installing Python dependencies..."
    install_dependencies
    echo ""

    # Step 5: Voice files
    info "Step 5/6: Downloading voice files..."
    download_voices
    echo ""

    # Step 6: System dependencies
    info "Step 6/6: Checking system dependencies..."
    if ! check_system_deps; then
        warn "Some system dependencies are missing. Install them before running the app."
    fi
    echo ""

    info "=== Setup complete! ==="
    echo ""
    info "To activate the virtual environment:"
    echo "   source env/bin/activate"
    echo ""
    info "To run the GUI:"
    echo "   python main.py"
}

# Run from project root
if [[ ! -f "requirements.txt" ]]; then
    error "Please run this script from the project root directory."
    exit 1
fi

main
