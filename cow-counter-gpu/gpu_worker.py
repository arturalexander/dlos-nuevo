#!/usr/bin/env python3
"""
GPU Worker para Cattle Vision
Procesa videos de drones para contar vacas usando YOLO

VERSIÓN CON AUTO-RETRY:
1. ⚡ HEALTH CHECK: Verifica GPU con nvidia-smi ANTES de todo
2. Si falla, guarda host_id en failedGpuHosts y devuelve job a cola
3. El monitor detecta el cambio y reintenta con otro host
4. Lee JOB_ID de variable de entorno
5. Obtiene datos del job desde Firestore
6. Descarga el video
7. Ejecuta YOLO para detección
8. Sube resultados a Firebase Storage
9. Actualiza Firestore con resultados
10. Se auto-destruye en Vast.ai
"""

import os
import sys
import json
import time
import subprocess
import requests
import traceback
from datetime import datetime

# Firebase Admin
import firebase_admin
from firebase_admin import credentials, firestore, storage

# Procesamiento
from cow_counter import process_video_with_yolo

# ============================================
# CONFIGURACIÓN
# ============================================

JOB_ID = os.environ.get('JOB_ID')
FIREBASE_PROJECT_ID = os.environ.get('FIREBASE_PROJECT_ID', 'dlos-ai')
FIREBASE_SERVICE_ACCOUNT = os.environ.get('FIREBASE_SERVICE_ACCOUNT', '')
CALLBACK_URL = os.environ.get('CALLBACK_URL', '')
CALLBACK_API_KEY = os.environ.get('CALLBACK_API_KEY', '')
AUTO_SHUTDOWN = os.environ.get('AUTO_SHUTDOWN', 'true').lower() == 'true'
VAST_API_KEY = os.environ.get('VAST_API_KEY', '')

MODEL_PATH = '/app/models/epoch174.pt'
WORK_DIR = '/tmp/cattle-vision'

# ============================================
# GPU HEALTH CHECK - LO PRIMERO QUE SE EJECUTA
# ============================================

def check_gpu_health():
    """
    Verifica que la GPU esté funcionando ANTES de hacer cualquier cosa.
    Si falla, auto-destruye la instancia inmediatamente para no perder dinero.
    
    Returns:
        dict con info de la GPU si OK, None si falla
    """
    print("\n" + "="*60)
    print("⚡ GPU HEALTH CHECK")
    print("="*60)
    
    gpu_info = {
        'nvidia_smi_ok': False,
        'torch_cuda_ok': False,
        'gpu_name': None,
        'gpu_memory_gb': None,
        'driver_version': None,
        'cuda_version': None
    }
    
    # ----------------------------------------
    # TEST 1: nvidia-smi (crítico)
    # ----------------------------------------
    print("\n🔍 Test 1: nvidia-smi...")
    try:
        result = subprocess.run(
            ['nvidia-smi', '--query-gpu=name,memory.total,driver_version', '--format=csv,noheader,nounits'],
            capture_output=True,
            text=True,
            timeout=30
        )
        
        if result.returncode != 0:
            print(f"   ❌ nvidia-smi falló con código: {result.returncode}")
            print(f"   stderr: {result.stderr}")
            return None
        
        # Parsear output: "NVIDIA GeForce RTX 3090, 24576, 535.154.05"
        output = result.stdout.strip()
        if output:
            parts = [p.strip() for p in output.split(',')]
            if len(parts) >= 3:
                gpu_info['gpu_name'] = parts[0]
                gpu_info['gpu_memory_gb'] = round(float(parts[1]) / 1024, 1)
                gpu_info['driver_version'] = parts[2]
        
        gpu_info['nvidia_smi_ok'] = True
        print(f"   ✅ nvidia-smi OK")
        print(f"      GPU: {gpu_info['gpu_name']}")
        print(f"      VRAM: {gpu_info['gpu_memory_gb']} GB")
        print(f"      Driver: {gpu_info['driver_version']}")
        
    except subprocess.TimeoutExpired:
        print("   ❌ nvidia-smi timeout (30s) - GPU colgada")
        return None
    except FileNotFoundError:
        print("   ❌ nvidia-smi no encontrado - driver no instalado")
        return None
    except Exception as e:
        print(f"   ❌ Error ejecutando nvidia-smi: {e}")
        return None
    
    # ----------------------------------------
    # TEST 2: PyTorch CUDA (crítico)
    # ----------------------------------------
    print("\n🔍 Test 2: PyTorch CUDA...")
    try:
        import torch
        
        if not torch.cuda.is_available():
            print("   ❌ torch.cuda.is_available() = False")
            return None
        
        # Intentar crear tensor en GPU para verificar que realmente funciona
        device_count = torch.cuda.device_count()
        if device_count == 0:
            print("   ❌ torch.cuda.device_count() = 0")
            return None
        
        # Test real: crear tensor en GPU
        try:
            test_tensor = torch.zeros(1).cuda()
            del test_tensor
            torch.cuda.empty_cache()
        except Exception as e:
            print(f"   ❌ No se puede crear tensor en GPU: {e}")
            return None
        
        gpu_info['torch_cuda_ok'] = True
        gpu_info['cuda_version'] = torch.version.cuda
        
        print(f"   ✅ PyTorch CUDA OK")
        print(f"      CUDA version: {gpu_info['cuda_version']}")
        print(f"      Devices: {device_count}")
        
    except ImportError:
        print("   ❌ PyTorch no instalado")
        return None
    except Exception as e:
        print(f"   ❌ Error verificando PyTorch CUDA: {e}")
        return None
    
    # ----------------------------------------
    # TEST 3: CUDA CDI check (informativo)
    # ----------------------------------------
    print("\n🔍 Test 3: CUDA libraries...")
    try:
        # Verificar que libcuda existe
        result = subprocess.run(['ldconfig', '-p'], capture_output=True, text=True, timeout=10)
        if 'libcuda' in result.stdout:
            print("   ✅ libcuda encontrada")
        else:
            print("   ⚠️ libcuda no en ldconfig (podría funcionar igual)")
        
        # Verificar nvidia-container-cli si existe
        result = subprocess.run(['which', 'nvidia-container-cli'], capture_output=True, timeout=10)
        if result.returncode == 0:
            print("   ✅ nvidia-container-cli disponible")
    except:
        pass  # Estos son solo informativos
    
    # ----------------------------------------
    # RESULTADO FINAL
    # ----------------------------------------
    print("\n" + "-"*60)
    if gpu_info['nvidia_smi_ok'] and gpu_info['torch_cuda_ok']:
        print("✅ GPU HEALTH CHECK PASSED")
        print(f"   {gpu_info['gpu_name']} ({gpu_info['gpu_memory_gb']} GB)")
        print("-"*60 + "\n")
        return gpu_info
    else:
        print("❌ GPU HEALTH CHECK FAILED")
        print("-"*60 + "\n")
        return None


def get_current_host_id():
    """
    Intenta obtener el host_id de Vast.ai actual
    Esto es crítico para excluir hosts malos en futuros reintentos
    """
    host_id = None
    
    # Método 1: Variable de entorno (si Vast la expone)
    host_id = os.environ.get('VAST_HOST_ID')
    if host_id:
        print(f"   📍 Host ID desde env: {host_id}")
        return int(host_id)
    
    # Método 2: Buscar en la API de Vast
    if VAST_API_KEY and JOB_ID:
        try:
            response = requests.get(
                'https://console.vast.ai/api/v0/instances/',
                headers={
                    'Authorization': f'Bearer {VAST_API_KEY}',
                    'Accept': 'application/json'
                },
                timeout=10
            )
            if response.ok:
                instances = response.json().get('instances', [])
                for inst in instances:
                    env_vars = inst.get('env', {})
                    if env_vars.get('JOB_ID') == JOB_ID:
                        host_id = inst.get('host_id')
                        if host_id:
                            print(f"   📍 Host ID desde API: {host_id}")
                            return int(host_id)
        except Exception as e:
            print(f"   ⚠️ No se pudo obtener host_id desde API: {e}")
    
    # Método 3: Parsear desde archivos de sistema (última opción)
    # Vast no siempre expone el host_id fácilmente, pero intentamos
    
    print("   ⚠️ No se pudo determinar host_id")
    return None


def emergency_shutdown(reason: str, gpu_info: dict = None):
    """
    Shutdown de emergencia cuando GPU no funciona.
    CRÍTICO: Guarda el host_id que falló en Firestore para evitar
    que se vuelva a usar en futuros reintentos.
    """
    print("\n" + "!"*60)
    print("🚨 EMERGENCY SHUTDOWN")
    print(f"   Razón: {reason}")
    print("!"*60)
    
    # Obtener host_id actual para blacklistearlo
    current_host_id = get_current_host_id()
    
    # Actualizar job en Firestore para auto-retry
    if JOB_ID and FIREBASE_SERVICE_ACCOUNT:
        try:
            print("\n📝 Devolviendo job a cola para auto-retry...")
            
            # Inicializar Firebase si no está ya
            if not firebase_admin._apps:
                cred_dict = json.loads(FIREBASE_SERVICE_ACCOUNT)
                cred = credentials.Certificate(cred_dict)
                firebase_admin.initialize_app(cred, {
                    'projectId': FIREBASE_PROJECT_ID,
                    'storageBucket': f'{FIREBASE_PROJECT_ID}.firebasestorage.app'
                })
            
            db = firestore.client()
            job_ref = db.collection('processing_jobs').document(JOB_ID)
            
            # Preparar datos de actualización
            update_data = {
                'status': 'queued',
                'lastError': f'GPU health check failed: {reason}',
                'retryCount': firestore.Increment(1),
                'updatedAt': firestore.SERVER_TIMESTAMP
            }
            
            # CRÍTICO: Guardar info de la GPU que falló
            if gpu_info:
                update_data['lastFailedGpu'] = gpu_info
            
            # CRÍTICO: Añadir host_id a la lista de hosts fallidos
            if current_host_id:
                update_data['failedGpuHosts'] = firestore.ArrayUnion([current_host_id])
                print(f"   🚫 Host {current_host_id} será excluido en próximos intentos")
            else:
                print("   ⚠️ No se pudo identificar host_id para excluir")
            
            job_ref.update(update_data)
            print("   ✅ Job devuelto a cola - el monitor lo reintentará automáticamente")
            
        except Exception as e:
            print(f"   ⚠️ No se pudo actualizar job: {e}")
            traceback.print_exc()
    
    # Destruir instancia lo más rápido posible
    shutdown_instance()
    
    # Salir con código de error
    sys.exit(1)


# ============================================
# FIREBASE INIT
# ============================================

def init_firebase():
    """Inicializa Firebase Admin SDK"""
    print("🔥 Inicializando Firebase...")
    
    try:
        # Si ya está inicializado (por emergency_shutdown), usar existente
        if firebase_admin._apps:
            db = firestore.client()
            bucket = storage.bucket()
            print("   ✅ Usando conexión existente")
            return db, bucket
        
        # Opción 1: Service account JSON en variable de entorno
        if FIREBASE_SERVICE_ACCOUNT:
            try:
                cred_dict = json.loads(FIREBASE_SERVICE_ACCOUNT)
                cred = credentials.Certificate(cred_dict)
                print("   ✅ Credenciales desde variable de entorno")
            except json.JSONDecodeError:
                # Podría ser un path al archivo
                if os.path.exists(FIREBASE_SERVICE_ACCOUNT):
                    cred = credentials.Certificate(FIREBASE_SERVICE_ACCOUNT)
                    print("   ✅ Credenciales desde archivo (path en env)")
                else:
                    raise ValueError("FIREBASE_SERVICE_ACCOUNT no es JSON válido ni path existente")
        
        # Opción 2: Archivo local
        elif os.path.exists('/app/firebase-service-account.json'):
            cred = credentials.Certificate('/app/firebase-service-account.json')
            print("   ✅ Credenciales desde archivo local")
        
        else:
            raise ValueError("No se encontraron credenciales de Firebase")
        
        # Inicializar app
        firebase_admin.initialize_app(cred, {
            'projectId': FIREBASE_PROJECT_ID,
            'storageBucket': f'{FIREBASE_PROJECT_ID}.firebasestorage.app'
        })
        
        db = firestore.client()
        bucket = storage.bucket()
        
        print(f"   ✅ Conectado a proyecto: {FIREBASE_PROJECT_ID}")
        
        return db, bucket
        
    except Exception as e:
        print(f"   ❌ Error inicializando Firebase: {e}")
        raise

# ============================================
# FUNCIONES AUXILIARES
# ============================================

def download_file(url: str, dest_path: str, max_retries: int = 3) -> bool:
    """Descarga archivo desde URL con reintentos"""
    
    for attempt in range(max_retries):
        print(f"📥 Descargando: {os.path.basename(dest_path)} (intento {attempt + 1}/{max_retries})...")
        
        try:
            response = requests.get(url, stream=True, timeout=600)
            response.raise_for_status()
            
            total_size = int(response.headers.get('content-length', 0))
            downloaded = 0
            
            with open(dest_path, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
                    downloaded += len(chunk)
                    
                    if total_size > 0:
                        percent = (downloaded / total_size) * 100
                        if downloaded % (1024 * 1024 * 10) < 8192:  # Cada ~10MB
                            print(f"   {percent:.1f}% ({downloaded / 1024 / 1024:.1f} MB)")
            
            # Verificar tamaño
            actual_size = os.path.getsize(dest_path)
            if total_size > 0 and actual_size < total_size * 0.99:
                raise Exception(f"Descarga incompleta: {actual_size}/{total_size} bytes")
            
            print(f"   ✅ Descargado: {actual_size / 1024 / 1024:.1f} MB")
            return True
            
        except Exception as e:
            print(f"   ❌ Error (intento {attempt + 1}): {e}")
            if os.path.exists(dest_path):
                os.remove(dest_path)
            
            if attempt < max_retries - 1:
                wait_time = (attempt + 1) * 5
                print(f"   ⏳ Esperando {wait_time}s antes de reintentar...")
                time.sleep(wait_time)
    
    return False


def upload_to_storage(bucket, local_path: str, remote_path: str) -> str:
    """Sube archivo a Firebase Storage y retorna URL pública"""
    print(f"📤 Subiendo: {os.path.basename(local_path)}...")
    
    try:
        blob = bucket.blob(remote_path)
        blob.upload_from_filename(local_path)
        blob.make_public()
        
        url = blob.public_url
        print(f"   ✅ URL: {url}")
        return url
        
    except Exception as e:
        print(f"   ❌ Error subiendo: {e}")
        return None


def upload_directory(bucket, local_dir: str, remote_prefix: str) -> dict:
    """Sube directorio completo a Storage"""
    urls = {}
    
    for root, dirs, files in os.walk(local_dir):
        for file in files:
            local_path = os.path.join(root, file)
            relative_path = os.path.relpath(local_path, local_dir)
            remote_path = f"{remote_prefix}/{relative_path}"
            
            url = upload_to_storage(bucket, local_path, remote_path)
            if url:
                urls[relative_path] = url
    
    return urls


def update_job_status(db, job_id: str, status: str, **kwargs):
    """Actualiza estado del job en Firestore"""
    try:
        job_ref = db.collection('processing_jobs').document(job_id)
        
        update_data = {
            'status': status,
            'updatedAt': firestore.SERVER_TIMESTAMP
        }
        update_data.update(kwargs)
        
        job_ref.update(update_data)
        print(f"📝 Job status: {status}")
        
    except Exception as e:
        print(f"⚠️ Error actualizando status: {e}")


def send_callback(job_id: str, status: str, results: dict = None, error: str = None):
    """Envía callback al servidor principal"""
    if not CALLBACK_URL:
        print("⚠️ No hay CALLBACK_URL configurado")
        return
    
    try:
        payload = {
            'jobId': job_id,
            'status': status,
            'timestamp': datetime.utcnow().isoformat()
        }
        
        if results:
            payload['results'] = results
        if error:
            payload['error'] = error
        
        headers = {
            'Content-Type': 'application/json'
        }
        if CALLBACK_API_KEY:
            headers['X-API-Key'] = CALLBACK_API_KEY
        
        response = requests.post(CALLBACK_URL, json=payload, headers=headers, timeout=30)
        print(f"📞 Callback enviado: {response.status_code}")
        
    except Exception as e:
        print(f"⚠️ Error enviando callback: {e}")


def shutdown_instance():
    """Auto-destruye la instancia de Vast.ai"""
    if not AUTO_SHUTDOWN:
        print("⚠️ Auto-shutdown desactivado")
        return
    
    if not VAST_API_KEY:
        print("⚠️ No hay VAST_API_KEY para shutdown")
        return
    
    print("\n🔌 Iniciando auto-shutdown...")
    
    try:
        instance_id = None
        
        # Método 1: Variable de entorno directa
        instance_id = os.environ.get('CONTAINER_ID') or os.environ.get('VAST_CONTAINERLABEL')
        
        # Método 2: Archivo de Vast
        if not instance_id and os.path.exists('/etc/vast_containerlabel'):
            with open('/etc/vast_containerlabel', 'r') as f:
                instance_id = f.read().strip()
        
        # Método 3: Archivo alternativo
        if not instance_id and os.path.exists('/var/vast/container_label'):
            with open('/var/vast/container_label', 'r') as f:
                instance_id = f.read().strip()
        
        # Método 4: Obtener de la API de Vast (listar mis instancias)
        if not instance_id:
            print("   🔍 Buscando instancia en API...")
            try:
                response = requests.get(
                    'https://console.vast.ai/api/v0/instances/',
                    headers={
                        'Authorization': f'Bearer {VAST_API_KEY}',
                        'Accept': 'application/json'
                    },
                    timeout=30
                )
                if response.ok:
                    instances = response.json().get('instances', [])
                    # Buscar instancia que tenga nuestro JOB_ID en env
                    for inst in instances:
                        env_vars = inst.get('env', {})
                        if env_vars.get('JOB_ID') == JOB_ID:
                            instance_id = str(inst.get('id'))
                            print(f"   📍 Encontrada por JOB_ID: {instance_id}")
                            break
            except Exception as e:
                print(f"   ⚠️ Error consultando API: {e}")
        
        if not instance_id:
            print("⚠️ No se pudo determinar instance ID - shutdown manual requerido")
            return
        
        print(f"   Instance ID: {instance_id}")
        
        # Destruir instancia
        response = requests.delete(
            f'https://console.vast.ai/api/v0/instances/{instance_id}/',
            headers={
                'Authorization': f'Bearer {VAST_API_KEY}',
                'Accept': 'application/json'
            },
            timeout=30
        )
        
        if response.status_code in [200, 204]:
            print("   ✅ Instancia marcada para destrucción")
        else:
            print(f"   ⚠️ Respuesta: {response.status_code} - {response.text}")
            
    except Exception as e:
        print(f"   ❌ Error en shutdown: {e}")

# ============================================
# PROCESO PRINCIPAL
# ============================================

def process_job(db, bucket, job_data: dict):
    """Procesa un job completo"""
    job_id = job_data.get('jobId') or job_data.get('job_id')
    
    print(f"\n{'='*60}")
    print(f"🐄 PROCESANDO JOB: {job_id}")
    print(f"{'='*60}")
    print(f"   Mission: {job_data.get('missionName', 'N/A')}")
    print(f"   Site: {job_data.get('siteName', 'N/A')}")
    print(f"   Video: {job_data.get('videoFileName', 'N/A')}")
    
    # Crear directorio de trabajo
    work_dir = os.path.join(WORK_DIR, job_id)
    os.makedirs(work_dir, exist_ok=True)
    
    output_dir = os.path.join(work_dir, 'output')
    os.makedirs(output_dir, exist_ok=True)
    
    start_time = time.time()
    
    try:
        # 1. ACTUALIZAR STATUS: processing
        update_job_status(db, job_id, 'processing', startedAt=firestore.SERVER_TIMESTAMP)
        
        # 2. VERIFICAR Y DESCARGAR VIDEO
        video_url = job_data.get('videoUrl')
        if not video_url:
            raise ValueError("No hay URL de video")
        
        # Verificar si la URL ha expirado
        video_expires_at = job_data.get('videoExpiresAt')
        if video_expires_at:
            try:
                from datetime import datetime
                expires_dt = datetime.fromisoformat(video_expires_at.replace('Z', '+00:00'))
                now = datetime.now(expires_dt.tzinfo)
                if now > expires_dt:
                    raise ValueError(f"URL del video expirada desde {video_expires_at}")
                
                time_left = (expires_dt - now).total_seconds() / 60
                print(f"⏰ URL expira en {time_left:.1f} minutos")
            except Exception as e:
                print(f"⚠️ No se pudo verificar expiración: {e}")
        
        video_path = os.path.join(work_dir, job_data.get('videoFileName', 'video.mp4'))
        
        if not download_file(video_url, video_path):
            raise Exception("Error descargando video")
        
        # 3. VERIFICAR MODELO
        if not os.path.exists(MODEL_PATH):
            raise FileNotFoundError(f"Modelo no encontrado: {MODEL_PATH}")
        
        print(f"\n🤖 Modelo YOLO: {MODEL_PATH}")
        
        # 4. PROCESAR VIDEO
        print(f"\n🔄 Iniciando procesamiento YOLO...")
        
        results = process_video_with_yolo(
            video_path=video_path,
            model_path=MODEL_PATH,
            output_dir=output_dir,
            save_video=False
        )
        
        processing_time = time.time() - start_time
        
        print(f"\n✅ Procesamiento completado en {processing_time/60:.2f} min")
        print(f"🐄 Vacas detectadas: {results.get('totalCows', 0)}")
        
        # 5. SUBIR RESULTADOS A STORAGE
        print(f"\n📤 Subiendo resultados a Firebase Storage...")
        
        storage_prefix = f"results/{job_data.get('organizationId', 'default')}/{job_id}"
        
        uploaded_urls = upload_directory(bucket, output_dir, storage_prefix)
        
        # Crear estructura de URLs para capturas
        captures_urls = {}
        captures = results.get('captures', {})
        
        for capture_type in ['max_cows', 'first_cow', 'closest_cow', 'furthest_cow', 'most_grouped', 'lone_cow']:
            if capture_type in captures and captures[capture_type].get('files'):
                files = captures[capture_type]['files']
                captures_urls[capture_type] = {
                    'clean': uploaded_urls.get(f"frames/{files.get('clean')}", ''),
                    'bbox': uploaded_urls.get(f"frames/{files.get('bbox')}", '')
                }
        
        # Capturas periódicas
        periodic_urls = []
        for p in captures.get('periodic', []):
            if p.get('files'):
                periodic_urls.append({
                    'frame': p.get('frame'),
                    'clean': uploaded_urls.get(f"frames/{p['files'].get('clean')}", ''),
                    'bbox': uploaded_urls.get(f"frames/{p['files'].get('bbox')}", '')
                })
        
        # 6. ACTUALIZAR FIRESTORE CON RESULTADOS
        final_results = {
            'summary': results.get('summary', {}),
            'flightInfo': results.get('flightInfo', {}),
            'totalCows': results.get('totalCows', 0),
            'cows': results.get('cows', []),
            'captures': captures_urls,
            'periodicCaptures': periodic_urls,
            'mapUrl': uploaded_urls.get('mapa.html', ''),
            'processedVideoUrl': uploaded_urls.get('processed.mp4', ''),
            'allFiles': uploaded_urls
        }
        
        update_job_status(
            db, job_id, 'completed',
            completedAt=firestore.SERVER_TIMESTAMP,
            processingTimeSeconds=round(processing_time, 2),
            results=final_results
        )
        
        # También actualizar el documento de vuelo
        flight_ref = db.collection('flights').document(job_data.get('flightId'))
        flight_ref.update({
            'processingStatus': 'completed',
            'results': final_results,
            'updatedAt': firestore.SERVER_TIMESTAMP
        })
        
        # 7. ENVIAR CALLBACK
        send_callback(job_id, 'completed', results=final_results)
        
        print(f"\n🎉 JOB COMPLETADO EXITOSAMENTE")
        print(f"{'='*60}\n")
        
        return True
        
    except Exception as e:
        error_msg = str(e)
        traceback_str = traceback.format_exc()
        
        print(f"\n❌ ERROR EN JOB: {error_msg}")
        print(traceback_str)
        
        # Actualizar status con error
        update_job_status(
            db, job_id, 'failed',
            error=error_msg,
            errorDetails=traceback_str,
            failedAt=firestore.SERVER_TIMESTAMP
        )
        
        # Callback de error
        send_callback(job_id, 'failed', error=error_msg)
        
        return False


def main():
    """Entry point principal"""
    print("\n" + "="*60)
    print("🚀 CATTLE VISION GPU WORKER v2.0 (AUTO-RETRY)")
    print("="*60)
    print(f"Timestamp: {datetime.utcnow().isoformat()}")
    print(f"JOB_ID: {JOB_ID}")
    print(f"Project: {FIREBASE_PROJECT_ID}")
    print(f"Auto-shutdown: {AUTO_SHUTDOWN}")
    
    # ==========================================
    # ⚡ HEALTH CHECK - ANTES DE TODO
    # ==========================================
    gpu_info = check_gpu_health()
    
    if not gpu_info:
        # GPU no funciona - emergency shutdown con auto-retry
        emergency_shutdown(
            reason="GPU health check failed - nvidia-smi o PyTorch CUDA no funcionan",
            gpu_info=gpu_info
        )
        # No llegamos aquí, emergency_shutdown hace sys.exit(1)
    
    # GPU OK - continuar normalmente
    print(f"🎮 GPU verificada: {gpu_info['gpu_name']} ({gpu_info['gpu_memory_gb']} GB)")
    
    # ==========================================
    # VALIDACIONES
    # ==========================================
    
    # Validar JOB_ID
    if not JOB_ID:
        print("\n❌ ERROR: JOB_ID no definido")
        print("   Debe pasar JOB_ID como variable de entorno")
        sys.exit(1)
    
    success = False
    
    try:
        # Inicializar Firebase
        db, bucket = init_firebase()
        
        # Obtener datos del job
        print(f"\n📋 Obteniendo job: {JOB_ID}")
        job_ref = db.collection('processing_jobs').document(JOB_ID)
        job_doc = job_ref.get()
        
        if not job_doc.exists:
            print(f"❌ Job no encontrado: {JOB_ID}")
            sys.exit(1)
        
        job_data = job_doc.to_dict()
        job_data['jobId'] = JOB_ID
        
        print(f"   ✅ Job encontrado")
        print(f"   Status actual: {job_data.get('status', 'unknown')}")
        print(f"   Retry count: {job_data.get('retryCount', 0)}/{job_data.get('maxRetries', 5)}")
        
        # Verificar que no esté ya procesado
        if job_data.get('status') in ['completed', 'processing']:
            print(f"\n⚠️ Job ya está {job_data.get('status')}, saltando...")
        else:
            # Procesar
            success = process_job(db, bucket, job_data)
        
    except Exception as e:
        print(f"\n❌ ERROR FATAL: {e}")
        traceback.print_exc()
    
    finally:
        # Auto-shutdown
        print("\n" + "="*60)
        if success:
            print("✅ Worker finalizado exitosamente")
        else:
            print("❌ Worker finalizado con errores")
        
        shutdown_instance()


if __name__ == '__main__':
    main()