#!/bin/bash
echo -e "\nBase Directory and Filename..."
BASEDIR00="$( cd "$( dirname "$0" )" && pwd )"
CURRDIR00=${BASEDIR00##*/}
FILENAME=`basename $0`; FILE=$(echo $FILENAME | cut -d '.' -f 1)
echo [$BASEDIR00] [$CURRDIR00] [$FILENAME] [$FILE]
echo "......."
~/commands/git/config/global/add/safe-directory.sh $FILE
~/commands/git/checkout/branch.sh $FILE
~/commands/git/fetch/origin.sh $FILE
~/commands/git/pull/origin.sh $FILE
exit 0
