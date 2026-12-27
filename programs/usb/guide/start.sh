#!/bin/sh
# Starts guide, which leads you through a short test with messages on the unit's screen. It writes
# only to this USB drive.
# Runs only once: started.txt makes sure that a restart of the unit can never turn into a loop.
# The unit calls this script because of the file HfoSnnk.ti, see programs/start_file.py.
U=/fs/U0
if [ -f $U/started.txt ]; then exit 0; fi
echo started > $U/started.txt
sh $U/run.sh > $U/log.txt 2>&1 < /dev/null &
