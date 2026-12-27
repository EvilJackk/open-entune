# Checks the unit's files with programs/src/entcheck.c, then switches the emulated unit off.
pipe &
time /guest/entcheck /guest/files.txt /dev/shmem/report.txt
grep -v ^OK /dev/shmem/report.txt
/proc/boot/shutdown -b
