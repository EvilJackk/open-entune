# Prepares the emulated unit. pclink.py runs this first, then starts pclink.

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
