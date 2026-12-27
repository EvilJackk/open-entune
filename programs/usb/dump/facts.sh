#!/bin/sh
# Lists what is running on the unit, with the unit's own tools at low priority. $1 is the folder for
# the lists. Everything here only reads.
# Left out on purpose: "pidin fds" and long lists of /dev/name, because both send messages to the
# unit's own programs, and "screenshot", because it waits for a key.
O=$1
for w in ar users info mem threads env channels irqs timers rmasks syspage; do
  pidin $w > $O/pidin_$w.txt 2>&1 < /dev/null
done
mount > $O/mount.txt 2>&1 < /dev/null
df > $O/df.txt 2>&1 < /dev/null
sloginfo > $O/slog.txt 2>&1 < /dev/null
ls -l /dev > $O/dev.txt 2>&1 < /dev/null
for d in /dev/shmem /dev/mq /dev/sem /tmp /var /pps; do
  echo "##### $d"
  ls -lR $d
done > $O/lists.txt 2>&1 < /dev/null
echo done > $O/done.txt
