#!/bin/sh
# Runs toolbox until the USB drive is unplugged. run.sh has copied this file and toolbox into
# memory, and what this script and toolbox print goes to session.txt there.
# $1 is the file that toolbox deletes when it has started well, see start.sh.
# toolbox ends with 5 when the drive is gone. Every other end leaves a report in the folder results:
#   10 and 11: the unit was not ready
#   90 and 91: toolbox stopped itself after a fault or a minute without an answer
#   126 and 127: the unit does not run programs from memory, so the one on the drive is used
#   from 128 on: something else ended it
# Then toolbox starts again. If a program from the drive still runs, it stops that first.
{
  U=/fs/U0
  M=/tmp/open_entune
  toolbox=$M/toolbox
  mkdir $U/results 2> /dev/null
  for n in 1 2 3 4 5 6; do
    $toolbox $U $M
    r=$?
    if [ $r -eq 5 ]; then break; fi
    echo start $n of $toolbox ended with $r
    k=1
    while [ -f $U/results/start_$k.txt ]; do k=$((k + 1)); done
    cat $M/session.txt $M/report.txt > $U/results/start_$k.txt
    if [ $r -eq 126 -o $r -eq 127 ]; then
      toolbox=$U/programs/toolbox
    elif [ $r -eq 10 -o $r -eq 11 ]; then
      sleep 20
    elif [ $r -ge 90 ]; then
      # Short, because the app gives up after 8 seconds without a new status
      sleep 2
    else
      break
    fi
  done
  rm -r $M
  if [ $r -lt 90 -o $r -eq 126 -o $r -eq 127 ]; then
    if [ -f $1 ]; then rm $1; fi
  fi
  exit
}
