#!/bin/sh
# Starts install, which puts the app in the folder "app" on the unit, or takes it away again.
# It asks on the screen before both. With a file remove.txt on the USB drive it does not ask and
# shows nothing: it only takes the app away.
# started1.txt to started3.txt are deleted when install is through. After three starts that were cut
# short nothing starts any more, so that a restart of the unit can never turn into a loop. Then
# delete these files on the PC.
# The unit calls this script because of the file HfoSnnk.ti, see programs/start_file.py.
U=/fs/U0
for n in 1 2 3; do
  if [ ! -f $U/started$n.txt ]; then
    echo started > $U/started$n.txt
    sh $U/run.sh $U/started$n.txt > $U/log.txt 2>&1 < /dev/null &
    exit 0
  fi
done
