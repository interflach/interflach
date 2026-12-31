INTER FLACH INTER - API para Render + MikroTik

CONTENIDO
- main.py: API compatible con las llamadas PPPoE del programa de escritorio.
- requirements.txt y render.yaml: despliegue en Render.
- inter_flach_inter.py: copia del programa de escritorio con campo para API_KEY.

FUNCIONES DEL PUENTE
- GET /api/pppoe/users: importa los PPP secrets (usuario, comentario, perfil e ID).
- POST /api/pppoe/users/{usuario}/disable: deshabilita el secret y desconecta la sesión activa.
- POST /api/pppoe/users/{usuario}/enable: vuelve a habilitar el secret.
- GET /: estado del servicio.

DESPLIEGUE
1. Sube el contenido de esta carpeta a un repositorio GitHub NUEVO o a una carpeta del repositorio.
2. En Render crea un Web Service conectado a ese repositorio. Root Directory debe ser la carpeta donde están main.py y requirements.txt.
3. Build Command: pip install -r requirements.txt
   Start Command: uvicorn main:app --host 0.0.0.0 --port $PORT
4. En Environment configura:
   API_KEY = una clave larga y aleatoria (guárdala; también se introduce en el programa).
   MIKROTIK_HOST = https://IP_O_DNS_DEL_ROUTER
   MIKROTIK_USER = usuario dedicado de RouterOS
   MIKROTIK_PASSWORD = contraseña de ese usuario
   MIKROTIK_VERIFY_TLS = true
5. Copia la URL HTTPS pública de Render. En el programa abre Menú > Configuraciones y pega la URL (ej. https://tu-servicio.onrender.com) y la misma API_KEY.

REQUISITO CRÍTICO DE RED
Render no puede alcanzar automáticamente una IP privada como 192.168.x.x. El MikroTik debe ser accesible desde Render por una VPN/túnel seguro (recomendado WireGuard) o una red privada compatible. NO publiques la API REST de MikroTik directamente en Internet ni abras los puertos de administración al mundo.

MIKROTIK
- Este backend usa la API REST de RouterOS v7 bajo /rest.
- Habilita www-ssl (HTTPS) de forma restringida a la VPN/origen autorizado. No uses HTTP sin cifrar.
- Crea un usuario dedicado con permisos mínimos necesarios para leer PPP secrets/active y modificar PPP secrets y eliminar sesiones activas. No uses el usuario admin principal.
- Si el certificado HTTPS es autofirmado, instala un certificado de confianza en el entorno o configura una CA adecuada; no desactives la validación TLS en producción.

IMPORTANTE SOBRE EL PROGRAMA
Este servidor solo implementa las funciones MikroTik que el archivo actual llama: listar usuarios PPPoE, cortar y reactivar. El resto (clientes, pagos, comprobantes, historial y alertas) permanece en la aplicación de escritorio y su base SQLite local. Render no convierte automáticamente esa aplicación Tkinter en una web ni sincroniza sus datos entre equipos.

PRUEBA
Abre https://TU-SERVICIO.onrender.com/ y debe devolver status online. La importación PPPoE requiere API_KEY correcta y conectividad VPN real hasta el router.
