#!/bin/sh
# $1 is the file that install deletes when it is through.
# The library folders are the ones from the unit's own start.sh. Exit codes 10 and 11 mean that the
# unit is not ready yet and nothing was sent: wait and try again.
# The braces make the shell read everything first, because the drive may be gone before the end.
{
  U=/fs/U0
  LD_LIBRARY_PATH=$LD_LIBRARY_PATH:/:/fs/sd0
  export LD_LIBRARY_PATH
  # Only one install at a time: the drive can be unplugged and plugged in again during a question.
  # /tmp is in memory, a restart empties it.
  if ! mkdir /tmp/open_entune; then
    rm $1
    exit
  fi
  report=1
  while [ -f $U/report$report.txt ]; do report=$((report + 1)); done
  if [ -f $U/remove.txt ]; then remove=remove; fi
  sleep 10
  for n in 1 2 3 4 5 6; do
    $U/install $U/report$report.txt $U/app $1 $remove
    r=$?
    if [ $r -ne 10 -a $r -ne 11 ]; then break; fi
    echo try $n ended with $r
    sleep 20
  done
  rm -r /tmp/open_entune
  # After a fault (90) or the time limit (91) this start counts, see start.sh.
  if [ $r -lt 90 -a -f $1 ]; then rm $1; fi
  exit
}
