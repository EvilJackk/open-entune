#!/bin/sh
# Starts three programs: entcheck only reads, writetest makes one temporary file and deletes it
# again, bootcopy copies /proc/boot to this USB drive.
# Runs at most twice, so that a restart of the unit can never turn into a loop.
# The unit calls this script because of the file HfoSnnk.ti, see programs/start_file.py.
O=/fs/U0/check
if [ -f $O/started2.txt ]; then exit 0; fi
n=1
if [ -f $O/started1.txt ]; then n=2; fi
echo started > $O/started$n.txt
sh $O/run.sh $n > $O/log$n.txt 2>&1 < /dev/null &
