# Root. argv: profile. The same start with the Windows drive not mounted.
cd /home/tester
umount -l /mnt/c
echo "mount rows for /mnt/c: $(grep -c ' /mnt/c ' /proc/mounts)"
su tester -c "cd; PYTHONPATH=/home/tester/head:/home/tester/deps python3 box.py head $1 start 'no drive mounted'"
