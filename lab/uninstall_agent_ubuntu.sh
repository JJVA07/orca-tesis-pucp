#!/usr/bin/env bash
# Deja el PC como estaba: detiene el agente y borra ~/orca. (No desinstala paquetes del sistema.)
pkill -f "$HOME/orca/venv/bin/python agent.py" 2>/dev/null || true
pkill iperf3 2>/dev/null || true
rm -rf "$HOME/orca" "$HOME/sut"
echo "Agente ORCA eliminado de $(hostname)"
