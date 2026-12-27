# Silent fakes for the serial and SPI devices that QEMU does not have.
# Each one is a terminal. What the unit sends to it is thrown away.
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
