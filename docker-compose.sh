#!/bin/bash
echo -e "\nBase Directory and Filename..."
BASEDIR00="$( cd "$( dirname "$0" )" && pwd )"
CURRDIR00=${BASEDIR00##*/}
FILENAME0=`basename $0`; FILE=$(echo $FILENAME0 | cut -d '.' -f 1)
echo [$BASEDIR00] [$CURRDIR00] [$FILENAME0] [$FILE]
echo "......."
cd $BASEDIR00
OPENAI_API_KEY=$(< keys/OPENAI_API_KEY.pem); 
OPENAI_API_KEY=${OPENAI_API_KEY//[$'\n\r']/};
echo [$OPENAI_API_KEY]
if [ $1 == "down" ]; then
  docker-compose -f $FILE.yml down
  exit 0
elif [ $1 == "restart" ]; then
  docker-compose -f $FILE.yml down
  OPENAI_API_KEY="$OPENAI_API_KEY" \
  docker-compose -f $FILE.yml up --build -d
  exit 0
elif [ $1 == "up" ]; then
  OPENAI_API_KEY="$OPENAI_API_KEY" \
  docker-compose -f $FILE.yml up --build -d
  exit 0
else
  echo "Usage: $1 [down|restart|up]"
  echo " down    - Stop the containers"
  echo " restart - Restart the containers"
  echo " up      - Start the containers"
  exit 0
fi
exit 0
