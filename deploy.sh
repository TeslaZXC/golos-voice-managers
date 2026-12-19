#!/bin/bash
# Выкладывает программу на сервер. Запуск из Git Bash: ./deploy.sh
# Ключи: ./deploy.sh keys переносит ключи нейросетей и голосов из .env на сервер.
set -e
cd "$(dirname "$0")"
export LC_ALL=C.UTF-8
tar czf - --exclude=__pycache__ app run.py requirements.txt "Голоса Google" "Голоса ElevenLabs" |
  ssh botlead 'set -e; cd /opt/voicebot; rm -rf app.new; mkdir app.new; tar xzf - -C app.new; chown -R root:voicebot app.new; chmod -R u=rwX,g=rX,o= app.new; rm -rf app.old; mv app app.old; mv app.new app; venv/bin/pip -q install -r app/requirements.txt'
if [ "$1" = keys ]; then
  { grep -E '^(GEMINI_API_KEY|AITUNNEL_API_KEY|YANDEX_API_KEY|YANDEX_FOLDER_ID|FISH_API_KEY|INWORLD_API_KEY|CARTESIA_API_KEY|ELEVENLABS_API_KEY)=' .env | tr -d '\r'
    echo "APP_PASSWORD=$(sed -n 's/^Пароль: *//p' 'Вход на сайт.txt' | tr -d '\r')"
    echo "APP_HOSTS=www.dartyr.fun"; echo "APP_BASE=/golos/"
    echo "GEMINI_PROXY=socks5h://127.0.0.1:10811,socks5h://127.0.0.1:10812,socks5h://127.0.0.1:10808"; } |
  ssh botlead 'umask 077; cat > /opt/voicebot/.env; chown voicebot: /opt/voicebot/.env'
fi
ssh botlead 'systemctl restart voicebot; for i in $(seq 30); do sleep 1; curl -s -o /dev/null -H "Host: www.dartyr.fun" http://127.0.0.1:18300/ && break; done; systemctl is-active voicebot; curl -s -o /dev/null -w "ответ %{http_code}\n" -H "Host: www.dartyr.fun" http://127.0.0.1:18300/'
