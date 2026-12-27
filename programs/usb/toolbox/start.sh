#!/bin/sh
# Starts the program toolbox: it does the jobs of the app Toolbox while the USB drive is plugged in.
# If the app is not on the unit yet, install asks first whether it may go there. With a file
# remove.txt on the drive it does not ask and shows nothing: it only takes the app away.
# started1.txt to started3.txt are deleted when a start went well. After three starts that were cut
# short nothing starts any more, so that a restart of the unit can never turn into a loop. Then
# delete these files on the PC. On a drive that is full or locked they cannot be written, so nothing
# starts from it.
# The unit calls this script because of the file HfoSnnk.ti, see programs/start_file.py.
U=/fs/U0
for n in 1 2 3; do
  if [ ! -f $U/started$n.txt ]; then
    echo started > $U/started$n.txt
    if [ ! -s $U/started$n.txt ]; then
      rm $U/started$n.txt
      exit 0
    fi
    sh $U/run.sh $U/started$n.txt > $U/log.txt 2>&1 < /dev/null &
    exit 0
  fi
done
