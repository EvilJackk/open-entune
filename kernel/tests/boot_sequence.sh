# The unit's own boot sequence:
#     python run.py full 80 tests/boot_sequence.sh
# It needs the replaced files that demo.py lists in REPLACE.

# The services of the unit that other programs need
pipe &
slogger &
mq &
waitfor /dev/slog 3
# An empty RAM disk for /tmp, with the folder of the shared message queues
devb-ram ram capacity=65536,nodinit blk cache=2m &
waitfor /dev/hd0 3
dinit -h -q /dev/hd0
mount -t qnx4 /dev/hd0 /tmp
mkdir /tmp/SHM
# Where the libraries and programs are
export LD_LIBRARY_PATH=/proc/boot:/lib:/usr/lib:/lib/dll:/usr/lib/graphics/jacinto6:/fs/sd0
export PATH=/proc/boot:/bin:/usr/bin:/sbin:/usr/sbin:/fs/sd0/cmd:/fs/sd0
# A terminal for every device that is missing in QEMU. What the unit sends to it is thrown away.
devc-pty -n 12 &
waitfor /dev/ptyp0 3
n=0
for d in ser4 spi-slave1 ser1 ser2 i2c4 i2c2 spi4 tiipc ipc
do
  ln -sP /dev/ttyp$n /dev/$d
  cat /dev/ptyp$n > /dev/null &
  n=$((n+1))
done
ls -l /dev/spi-slave1 /dev/ser4
# Lists the programs after 58 seconds, also when the unit is busy
cat > /tmp/watch.sh <<'X'
sleep 58
pidin -F "%a %b %n %p %J %B"
X
on -p 200 ksh /tmp/watch.sh &
# The unit's own boot sequence, then its log
cd /fs/sd0
on -p 150 taskmgr.exe &
sleep 66
sloginfo
