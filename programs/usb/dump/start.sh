#!/bin/sh
# Starts dump, which copies the whole unit to this USB drive. It only reads from the unit.
# If it was cut short, the next start goes on where it stopped. Six starts at most, so that a
# restart of the unit can never turn into a loop.
# The unit calls this script because of the file HfoSnnk.ti, see programs/start_file.py.
U=/fs/U0
if [ -f $U/copy/all_done ]; then exit 0; fi
for n in 1 2 3 4 5 6; do
  if [ ! -f $U/started$n.txt ]; then
    echo started > $U/started$n.txt
    sh $U/run.sh $n > $U/log$n.txt 2>&1 < /dev/null &
    exit 0
  fi
done
