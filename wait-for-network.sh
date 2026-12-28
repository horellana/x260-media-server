# wait-for-network.sh ORDEN...   espera a tener red y luego ejecuta ORDEN.
#
# Los contenedores montan /etc/resolv.conf al arrancar: si no existe, fallan, y si
# es antiguo se quedan con él.  Se espera aquí, en el proceso del servicio, y no en
# un servicio de Shepherd aparte: Shepherd no puede cancelar un servicio a medio
# arrancar y el equipo se colgaría al apagarlo sin red.
file=/etc/resolv.conf
until nm-online -q -t 30 && [ -e "$file" ]; do sleep 2; done

# NetworkManager lo reemplaza al llegar IPv4 e IPv6: esperar 4 s sin cambios.
same=0 last=
for ((i = 0; i < 20 && same < 4; i++)); do
  sleep 1
  now=$(stat -c %i.%Y "$file" 2>/dev/null)
  if [ -n "$now" ] && [ "$now" = "$last" ]; then same=$((same + 1)); else same=0; fi
  last=$now
done
PATH=$OLD_PATH
exec "$@"
