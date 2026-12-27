#!/bin/sh
# Runs the three programs one after the other. $1 is the number of this run.
O=/fs/U0/check
$O/entcheck $O/files.txt $O/report$1.txt > $O/screen$1.txt 2>&1 < /dev/null
$O/writetest $O/write$1.txt > $O/wscreen$1.txt 2>&1 < /dev/null
$O/bootcopy $O/boot.txt $O/boot$1 $O/bootreport$1.txt > $O/bscreen$1.txt 2>&1 < /dev/null
# The type of the processor: the unit's own tool reads one address, never again after a restart.
if [ ! -f $O/chip1.txt ]; then
  sleep 5
  /proc/boot/on -p 5 /fs/sd0/cmd/opereg -r 0x4A002134 chip_type > $O/chip$1.txt 2>&1 < /dev/null
fi
echo finished > $O/finished$1.txt
