#!/bin/sh
# $1 is the file that is deleted when this start went well, see start.sh.
# install ends with 38 and says nothing if exactly the app from the drive is on the unit already.
# Only then toolbox starts, from memory, so that the drive can be unplugged at any time.
# The library folders are the ones from the unit's own start.sh. Exit codes 10 and 11 mean that the
# unit is not ready yet and nothing was sent: wait and try again.
# The braces make the shell read everything first, because the drive may be gone before the end.
{
  U=/fs/U0
  M=/tmp/open_entune
  LD_LIBRARY_PATH=$LD_LIBRARY_PATH:/:/fs/sd0
  export LD_LIBRARY_PATH
  # Only one at a time. When the drive is unplugged and plugged in again, the last toolbox needs
  # some time to notice it and to end. /tmp is in memory, a restart empties it.
  n=0
  until mkdir $M 2> /dev/null; do
    n=$((n + 1))
    if [ $n -gt 60 ]; then
      rm $1
      exit
    fi
    sleep 3
  done
  report=1
  while [ -f $U/report$report.txt ]; do report=$((report + 1)); done
  mode=toolbox
  if [ -f $U/remove.txt ]; then mode=remove; fi
  sleep 10
  for n in 1 2 3 4 5 6; do
    $U/programs/install $U/report$report.txt $U/app $1 $mode
    r=$?
    if [ $r -ne 10 -a $r -ne 11 ]; then break; fi
    echo try $n ended with $r
    sleep 20
  done
  if [ $r -eq 38 ]; then
    rm $U/report$report.txt
    if cp $U/programs/toolbox $U/programs/session.sh $M && chmod 755 $M/toolbox; then
      exec sh $M/session.sh $1 > $M/session.txt 2>&1
    fi
  fi
  rm -r $M
  # After a fault (90) or the time limit (91) this start counts, see start.sh.
  if [ $r -lt 90 -a -f $1 ]; then rm $1; fi
  exit
}
