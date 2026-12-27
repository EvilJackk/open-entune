#!/bin/sh
# Takes the place of the unit's "shutdown", so that the emulated unit keeps running. Prints who
# wanted to restart the unit.
echo SHUTDOWN CALLED: $* parent $PPID
/proc/boot/pidin arg
