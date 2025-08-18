#!/bin/bash
echo -e "\nBase Directory and Filename..."
BASEDIR00="$( cd "$( dirname "$0" )" && pwd )"
CURRDIR00=${BASEDIR00##*/}
FILENAME0=`basename $0`; FILE=$(echo $FILENAME0 | cut -d '.' -f 1)
echo [$BASEDIR00] [$CURRDIR00] [$FILENAME0] [$FILE]
echo "......."
cd $BASEDIR00
cd $BASEDIR00
OPENAI_API_KEY=$(< keys/OPENAI_API_KEY.pem); 
OPENAI_API_KEY=${OPENAI_API_KEY//[$'\n\r']/};
echo [$OPENAI_API_KEY]
# Non-streaming example
curl -N http://localhost:8080/proxy/openai/v1/chat/completions \
-H "Content-Type: application/json" \
-H "Authorization: Bearer $OPENAI_API_KEY" \
-d '{"model":"gpt-4o-mini","stream":true,"messages":[{"role":"user","content":"Count to three"}]}'
exit 0
