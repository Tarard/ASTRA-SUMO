#!/bin/bash
# usage: run.sh <name> <astra args...>   (wrapper only: timing and exit code)
cd /root/exp/repro; export PYTHONPATH=/root/ASTRA-repro35/plugins/astra-sumo/src
n=$1; shift; date -u +%s > $n.start
/root/ASTRA-build/.venv/bin/astra "$@" --json > $n.stdout.json 2> $n.stderr.txt; echo $? > $n.exit; date -u +%s > $n.end
