#!/bin/sh
# $1 is the number of this run.
# The library folders are the ones from the unit's own start.sh. Exit codes 10 and 11 mean that the
# unit is not ready yet and nothing was sent: wait and try again.
# Exit codes 90 and 91 mean that the program stopped itself, after a fault or a minute without an
# answer: start it again. It goes on where it was and leaves out what stopped it.
U=/fs/U0
LD_LIBRARY_PATH=$LD_LIBRARY_PATH:/:/fs/sd0
export LD_LIBRARY_PATH
if [ ! -f $U/facts/done.txt ]; then /proc/boot/on -p 5 sh $U/facts.sh $U/facts & fi
sleep 12
for n in 1 2 3 4 5 6; do
  $U/dump $U/report$1_$n.txt $U/list.txt $U/copy
  r=$?
  case $r in 10|11|90|91) ;; *) break ;; esac
  echo try $n ended with $r
  sleep 20
done
