#!/bin/sh
# The library folders are the ones from the unit's own start.sh. Exit codes 10 and 11 mean that the
# unit is not ready yet and nothing was sent: wait and try again.
U=/fs/U0
LD_LIBRARY_PATH=$LD_LIBRARY_PATH:/:/fs/sd0
export LD_LIBRARY_PATH
sleep 10
for n in 1 2 3 4 5 6; do
  $U/notify $U/report.txt "This test is done. You can unplug the USB drive and turn off the truck."
  r=$?
  echo try $n ended with $r
  if [ $r -ne 10 -a $r -ne 11 ]; then break; fi
  sleep 20
done
