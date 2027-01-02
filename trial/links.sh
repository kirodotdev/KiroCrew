# argv: on|off, profile. Links the made-up ~/.aws and ~/.ssh to the profile's.
for d in .aws .ssh; do
  if [ "$1" = on ]; then
    mv ~/$d ~/$d-own
    ln -s "$2/$d" ~/$d
  else
    rm ~/$d
    mv ~/$d-own ~/$d
  fi
done
ls -la ~ | grep -E 'aws|ssh'
