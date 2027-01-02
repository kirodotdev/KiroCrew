useradd -m -s /bin/bash tester
# Linux permissions on the drive, as a person who links ~/.ssh there needs: ssh refuses
# a config that others may write.
printf '[user]\ndefault=tester\n[automount]\noptions="metadata,umask=77,fmask=11"\n' >> /etc/wsl.conf
