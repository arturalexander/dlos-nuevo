#!/usr/bin/env python3
"""
Cow Counter Module - YOLO Processing con memoria de ruta del dron
Funciones de detección y tracking para videos de drones
INCLUYE: Cálculo de hectáreas basado en convex hull de trayectoria GPS
INCLUYE: Captura individual por cada vaca confirmada (imagen completa)
"""

import cv2
from ultralytics import YOLO
import torch
import time
from collections import defaultdict
import numpy as np
import os
import re
import math
import subprocess

# ============================================
# CONFIGURACIÓN
# ============================================

DESIRED_RESOLUTION = (1280, 720)
CONFIDENCE_THRESHOLD = 0.66
IOU_THRESHOLD = 0.4
TARGET_CLASS = 0  # vacas
SKIP_FRAMES = 9

MIN_CONTINUOUS_SECONDS = 0.3
MIN_DETECTIONS = 2
MAX_FRAMES_GAP = 300
MAX_DISAPPEAR_FRAMES = 8

DRONE_PATH_RADIUS_METERS = 15.0
DRONE_PATH_MIN_DISTANCE = 5.0
CAPTURE_INTERVAL_FRAMES = 300

CAMERA_FOV_HORIZONTAL = 88.0
CAMERA_FOV_VERTICAL = 58.0


# ============================================
# EXTRACCIÓN SRT
# ============================================

def extract_srt_from_mp4(video_path):
    """Extrae subtítulos embebidos del MP4"""
    temp_srt = video_path.replace('.mp4', '_extracted.srt')
    
    print(f"🎬 Extrayendo SRT de: {os.path.basename(video_path)}...")
    
    try:
        result = subprocess.run([
            'ffmpeg', '-y', '-i', video_path,
            '-map', '0:s:0?', '-c:s', 'srt', temp_srt
        ], capture_output=True, text=True, timeout=30)
        
        if os.path.exists(temp_srt) and os.path.getsize(temp_srt) > 100:
            print(f"   ✅ SRT extraído")
            return temp_srt
        else:
            print(f"   ⚠️ No hay subtítulos embebidos")
            return None
            
    except Exception as e:
        print(f"   ❌ Error: {e}")
        return None


# ============================================
# FUNCIONES GPS
# ============================================

def parse_srt_file(srt_path):
    """Parsea SRT y retorna dict frame -> telemetry"""
    telemetry = {}
    
    if not os.path.exists(srt_path):
        return telemetry
    
    with open(srt_path, 'r', encoding='utf-8') as f:
        content = f.read()
    
    pattern = r'FrameCnt:\s*(\d+).*?\[latitude:\s*([-\d.]+)\].*?\[longitude:\s*([-\d.]+)\].*?\[rel_alt:\s*([-\d.]+).*?abs_alt:\s*([-\d.]+)\].*?\[gb_yaw:\s*([-\d.]+).*?gb_pitch:\s*([-\d.]+).*?gb_roll:\s*([-\d.]+)\]'
    
    for match in re.finditer(pattern, content, re.DOTALL):
        frame_num = int(match.group(1))
        telemetry[frame_num] = {
            'latitude': float(match.group(2)),
            'longitude': float(match.group(3)),
            'rel_alt': float(match.group(4)),
            'abs_alt': float(match.group(5)),
            'yaw': float(match.group(6)),
            'pitch': float(match.group(7)),
            'roll': float(match.group(8))
        }
    
    return telemetry


def haversine_distance(lat1, lon1, lat2, lon2):
    """Distancia en metros entre dos puntos GPS"""
    R = 6371000
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    
    a = math.sin(delta_phi/2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda/2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
    
    return R * c


def pixel_to_gps(bbox_center_x, bbox_center_y, frame_width, frame_height, 
                 drone_lat, drone_lon, altitude, pitch, yaw, 
                 fov_h=CAMERA_FOV_HORIZONTAL, fov_v=CAMERA_FOV_VERTICAL):
    """Convierte píxel a coordenadas GPS"""
    norm_x = (bbox_center_x - frame_width/2) / (frame_width/2)
    norm_y = (bbox_center_y - frame_height/2) / (frame_height/2)
    
    angle_x = norm_x * (fov_h / 2)
    angle_y = norm_y * (fov_v / 2)
    
    effective_pitch = pitch + angle_y
    
    if effective_pitch > -5:
        return None
    
    horizontal_distance = altitude / abs(math.tan(math.radians(effective_pitch)))
    bearing = yaw + angle_x
    
    lat1 = math.radians(drone_lat)
    lon1 = math.radians(drone_lon)
    bearing_rad = math.radians(bearing)
    
    R = 6371000
    
    lat2 = math.asin(math.sin(lat1) * math.cos(horizontal_distance/R) +
                     math.cos(lat1) * math.sin(horizontal_distance/R) * math.cos(bearing_rad))
    
    lon2 = lon1 + math.atan2(math.sin(bearing_rad) * math.sin(horizontal_distance/R) * math.cos(lat1),
                             math.cos(horizontal_distance/R) - math.sin(lat1) * math.sin(lat2))
    
    return (math.degrees(lat2), math.degrees(lon2))


# ============================================
# CÁLCULO DE HECTÁREAS
# ============================================

def latlon_to_meters(lat, lon, ref_lat, ref_lon):
    """Convierte lat/lon a coordenadas métricas relativas a un punto de referencia"""
    R = 6371000
    y = (lat - ref_lat) * (math.pi / 180) * R
    x = (lon - ref_lon) * (math.pi / 180) * R * math.cos(math.radians(ref_lat))
    return x, y


def calculate_convex_hull_area(points):
    """Calcula el área de un convex hull de puntos en metros cuadrados"""
    if len(points) < 3:
        return 0.0
    
    points = np.array(points)
    
    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    
    points = sorted(points.tolist(), key=lambda p: (p[0], p[1]))
    
    if len(points) <= 1:
        return 0.0
    
    lower = []
    for p in points:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    
    upper = []
    for p in reversed(points):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    
    hull = lower[:-1] + upper[:-1]
    
    if len(hull) < 3:
        return 0.0
    
    n = len(hull)
    area = 0.0
    for i in range(n):
        j = (i + 1) % n
        area += hull[i][0] * hull[j][1]
        area -= hull[j][0] * hull[i][1]
    
    return abs(area) / 2.0


def calculate_coverage_hectares(telemetry_data):
    """Calcula las hectáreas cubiertas basándose en el convex hull de la trayectoria GPS"""
    if not telemetry_data or len(telemetry_data) < 3:
        return {'area_m2': 0.0, 'hectares': 0.0, 'hull_points': 0}
    
    unique_points = []
    last_lat, last_lon = None, None
    min_distance = 2.0
    
    for frame in sorted(telemetry_data.keys()):
        telem = telemetry_data[frame]
        lat, lon = telem['latitude'], telem['longitude']
        
        if last_lat is not None:
            dist = haversine_distance(last_lat, last_lon, lat, lon)
            if dist < min_distance:
                continue
        
        unique_points.append((lat, lon))
        last_lat, last_lon = lat, lon
    
    if len(unique_points) < 3:
        return {'area_m2': 0.0, 'hectares': 0.0, 'hull_points': len(unique_points)}
    
    ref_lat = sum(p[0] for p in unique_points) / len(unique_points)
    ref_lon = sum(p[1] for p in unique_points) / len(unique_points)
    
    meter_points = []
    for lat, lon in unique_points:
        x, y = latlon_to_meters(lat, lon, ref_lat, ref_lon)
        meter_points.append((x, y))
    
    area_m2 = calculate_convex_hull_area(meter_points)
    hectares = area_m2 / 10000.0
    
    print(f"📐 Área calculada:")
    print(f"   Puntos GPS únicos: {len(unique_points)}")
    print(f"   Área: {area_m2:.2f} m² = {hectares:.2f} hectáreas")
    
    return {
        'area_m2': round(area_m2, 2),
        'hectares': round(hectares, 2),
        'hull_points': len(unique_points)
    }


# ============================================
# MEMORIA DE RUTA DEL DRON
# ============================================

class DronePathMemory:
    """Sistema de memoria de ruta del dron"""
    
    def __init__(self, radius_m=DRONE_PATH_RADIUS_METERS, min_distance_m=DRONE_PATH_MIN_DISTANCE):
        self.path_waypoints = []
        self.radius_m = radius_m
        self.min_distance_m = min_distance_m
        self.last_saved_position = None
    
    def add_drone_position(self, lat, lon, frame_num):
        current_pos = (lat, lon)
        
        if self.last_saved_position is not None:
            distance = haversine_distance(
                self.last_saved_position[0], self.last_saved_position[1], lat, lon
            )
            if distance < self.min_distance_m:
                return False
        
        self.path_waypoints.append({'lat': lat, 'lon': lon, 'frame': frame_num})
        self.last_saved_position = current_pos
        return True
    
    def is_revisiting_area(self, lat, lon, current_frame, min_frame_gap=150):
        if len(self.path_waypoints) == 0:
            return False
        
        for waypoint in self.path_waypoints[:-5]:
            distance = haversine_distance(lat, lon, waypoint['lat'], waypoint['lon'])
            frames_diff = current_frame - waypoint['frame']
            
            if distance < self.radius_m and frames_diff > min_frame_gap:
                return True
        
        return False
    
    def get_stats(self):
        if len(self.path_waypoints) < 2:
            return {'waypoints': 0, 'total_distance_m': 0}
        
        total_distance = 0
        for i in range(1, len(self.path_waypoints)):
            prev, curr = self.path_waypoints[i-1], self.path_waypoints[i]
            total_distance += haversine_distance(prev['lat'], prev['lon'], curr['lat'], curr['lon'])
        
        return {'waypoints': len(self.path_waypoints), 'total_distance_m': round(total_distance, 2)}


# ============================================
# FUNCIONES AUXILIARES
# ============================================

def calculate_distance(pos1, pos2):
    return np.sqrt((pos1[0] - pos2[0])**2 + (pos1[1] - pos2[1])**2)


def is_potential_duplicate(track_id, current_frame, current_position, cow_database):
    if track_id not in cow_database:
        return False
    cow = cow_database[track_id]
    if (current_frame - cow['last_seen']) > MAX_FRAMES_GAP:
        if cow['positions'] and calculate_distance(current_position, cow['positions'][-1]) > 200:
            return True
    return False


def save_dual_capture(clean_frame, drawn_frame, name_prefix, frame_num, output_dir):
    frames_dir = os.path.join(output_dir, 'frames')
    os.makedirs(frames_dir, exist_ok=True)
    
    f_clean = f"{name_prefix}_clean_frame_{frame_num}.jpg"
    f_bbox = f"{name_prefix}_bbox_frame_{frame_num}.jpg"
    
    cv2.imwrite(os.path.join(frames_dir, f_clean), clean_frame)
    cv2.imwrite(os.path.join(frames_dir, f_bbox), drawn_frame)
    
    return {'clean': f_clean, 'bbox': f_bbox}


def save_cow_capture(clean_frame, bbox_frame, track_id, box, frame_num, output_dir):
    """
    Guarda una captura para una vaca individual.
    Solo guarda el frame completo con bbox marcado.
    """
    cows_dir = os.path.join(output_dir, 'cows')
    os.makedirs(cows_dir, exist_ok=True)
    
    x1, y1, x2, y2 = map(int, box)
    
    # Solo guardamos la imagen completa con el bbox
    f_image = f"cow_{track_id}.jpg"
    
    cv2.imwrite(os.path.join(cows_dir, f_image), bbox_frame)
    
    return {
        'image': f_image,
        'frame': frame_num,
        'bbox': [x1, y1, x2, y2]
    }


def convert_to_serializable(obj):
    if isinstance(obj, np.integer):
        return int(obj)
    elif isinstance(obj, np.floating):
        return float(obj)
    elif isinstance(obj, np.ndarray):
        return obj.tolist()
    return obj


# ============================================
# GENERACIÓN DE MAPA
# ============================================

def generar_mapa_interactivo_con_ruta(telemetry_data, confirmed_data, drone_path, output_file):
    """Genera mapa HTML interactivo"""
    try:
        import folium
        from folium.plugins import HeatMap, AntPath
    except ImportError:
        print("⚠️ Instalando folium...")
        subprocess.check_call(['pip', 'install', 'folium'])
        import folium
        from folium.plugins import HeatMap, AntPath
    
    if not telemetry_data:
        return
    
    print("🗺️ Generando mapa...")
    
    all_lats = [t['latitude'] for t in telemetry_data.values()]
    all_lons = [t['longitude'] for t in telemetry_data.values()]
    center_lat, center_lon = sum(all_lats) / len(all_lats), sum(all_lons) / len(all_lons)
    
    # CAMBIO 1: Reducir zoom inicial de 17 a 15 (o incluso 14)
    m = folium.Map(
        location=[center_lat, center_lon],
        zoom_start=15,  # ← CAMBIO AQUÍ (antes era 17)
        tiles='https://mt1.google.com/vt/lyrs=s&x={x}&y={y}&z={z}',
        attr='Google Satellite'
    )
    
    folium.TileLayer('OpenStreetMap', name='Mapa').add_to(m)
    
    # Ruta del dron
    path_coords = [[t['latitude'], t['longitude']] for t in telemetry_data.values()]
    AntPath(locations=path_coords, delay=800, weight=2, color='#00BFFF', pulse_color='white').add_to(m)
    
    # CAMBIO 2: Añadir fit_bounds para ajustar automáticamente al contenido
    # Esto ajusta el mapa para mostrar toda la trayectoria
    if len(path_coords) > 0:
        m.fit_bounds(path_coords, padding=(30, 30))  # ← AÑADE ESTA LÍNEA
    
    # Marcadores inicio/fin
    folium.Marker(path_coords[0], popup='🛫 Inicio', icon=folium.Icon(color='green', icon='play')).add_to(m)
    folium.Marker(path_coords[-1], popup='🛬 Fin', icon=folium.Icon(color='red', icon='stop')).add_to(m)
    

    # Waypoints
    waypoints_layer = folium.FeatureGroup(name='Waypoints')
    for wp in drone_path.path_waypoints[::10]:
        folium.CircleMarker(
            location=[wp['lat'], wp['lon']], radius=2, color='blue',
            fill=True, fill_opacity=0.3, popup=f"Frame {wp['frame']}"
        ).add_to(waypoints_layer)
    waypoints_layer.add_to(m)
    
    # Vacas
    heat_data = []
    cows_layer = folium.FeatureGroup(name='Vacas')
    
    for vaca in confirmed_data:
        if vaca.get('gps_location'):
            lat_v, lon_v = vaca['gps_location']
            heat_data.append([lat_v, lon_v])
            
            folium.CircleMarker(
                location=[lat_v, lon_v], radius=4, color='yellow',
                fill=True, fill_color='lime', fill_opacity=0.9,
                popup=f"ID:{vaca['track_id']}"
            ).add_to(cows_layer)
    
    cows_layer.add_to(m)
    
    if heat_data:
        HeatMap(heat_data, radius=15).add_to(m)
    
    folium.LayerControl().add_to(m)
    m.save(output_file)
    print(f"✅ Mapa: {output_file}")


# ============================================
# FUNCIÓN PRINCIPAL DE PROCESAMIENTO
# ============================================

def process_video_with_yolo(video_path, model_path, output_dir, save_video=False):
    """
    Procesa video con YOLO y tracking con memoria de ruta
    """
    
    print(f"\n{'='*60}")
    print(f"🐄 YOLO PROCESSING")
    print(f"{'='*60}")
    
    os.makedirs(output_dir, exist_ok=True)
    
    # Device
    device = 0 if torch.cuda.is_available() else 'cpu'
    print(f"Device: {'GPU (' + torch.cuda.get_device_name(0) + ')' if device == 0 else 'CPU'}")
    
    # SRT / Telemetría
    srt_path = extract_srt_from_mp4(video_path)
    if not srt_path:
        srt_path = video_path.replace('.mp4', '.srt')
        if not os.path.exists(srt_path):
            srt_path = None
    
    telemetry_data = {}
    if srt_path:
        telemetry_data = parse_srt_file(srt_path)
        print(f"✅ GPS: {len(telemetry_data)} frames con telemetría")
    
    # Modelo
    model = YOLO(model_path)
    print(f"✅ Modelo: {model_path}")
    
    # Video
    cap = cv2.VideoCapture(video_path)
    fps = int(cap.get(cv2.CAP_PROP_FPS))
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    
    # Calcular duración real del video
    video_duration_seconds = total_frames / fps if fps > 0 else 0
    video_duration_minutes = video_duration_seconds / 60
    
    print(f"📹 FPS: {fps}, Total frames: {total_frames:,}, Duración: {video_duration_minutes:.2f} min")
    
    # Video writer
    video_writer = None
    if save_video:
        output_video_path = os.path.join(output_dir, 'processed.mp4')
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')
        video_writer = cv2.VideoWriter(output_video_path, fourcc, fps, DESIRED_RESOLUTION)
    
    # Inicializar tracking
    drone_path = DronePathMemory()
    
    cow_database = defaultdict(lambda: {
        'first_seen': 0, 'last_seen': 0, 'count': 0, 'positions': [],
        'active': True, 'continuous_start': None, 'continuous_frames': 0,
        'is_confirmed': False, 'frames_disappeared': 0,
        'gps_location': None, 'in_revisited_area': False, 'bbox_center': None,
        'capture': None, 'best_box': None, 'best_frame': None, 'best_box_area': 0
    })
    
    confirmed_cows = set()
    finalized_ids = set()
    all_unique_ids = set()
    pending_ids = set()
    
    # Para guardar capturas pendientes de vacas
    pending_cow_captures = {}
    
    frame_count = 0
    processed_count = 0
    max_confirmed_simultaneous = 0
    min_continuous_frames = int(MIN_CONTINUOUS_SECONDS * fps)
    revisited_area_count = 0
    
    captures_metadata = {
        'max_cows': {'count': -1, 'files': None, 'frame': -1, 'telemetry': None},
        'first_cow': {'files': None, 'frame': -1, 'telemetry': None},
        'closest_cow': {'area': float('inf'), 'files': None, 'frame': -1, 'telemetry': None},
        'furthest_cow': {'area': 0, 'files': None, 'frame': -1, 'telemetry': None},
        'most_grouped': {'avg_dist': float('inf'), 'files': None, 'frame': -1, 'telemetry': None},
        'lone_cow': {'avg_dist': 0, 'files': None, 'frame': -1, 'telemetry': None},
        'periodic': []
    }
    
    print("\n🔄 Procesando...\n")
    start_time = time.time()
    
    while True:
        # Skip frames
        if SKIP_FRAMES > 0:
            for _ in range(SKIP_FRAMES):
                cap.grab()
                frame_count += 1
        
        ret, frame = cap.read()
        if not ret:
            break
        
        frame_count += 1
        processed_count += 1
        
        # Telemetría actual
        telem = telemetry_data.get(frame_count, None)
        
        # Verificar revisita
        is_revisiting = False
        if telem is not None:
            drone_path.add_drone_position(telem['latitude'], telem['longitude'], frame_count)
            is_revisiting = drone_path.is_revisiting_area(telem['latitude'], telem['longitude'], frame_count)
        
        # Resize
        resized_frame = cv2.resize(frame, DESIRED_RESOLUTION, interpolation=cv2.INTER_LINEAR)
        bbox_frame = resized_frame.copy()
        
        # YOLO tracking
        results = model.track(
            source=resized_frame,
            conf=CONFIDENCE_THRESHOLD,
            iou=IOU_THRESHOLD,
            persist=True,
            verbose=False,
            device=device,
            tracker="botsort.yaml",
            classes=[TARGET_CLASS]
        )
        
        current_frame_ids = set()
        current_confirmed_ids = set()
        current_boxes = []
        
        for r in results:
            if r.boxes.id is None:
                continue
            
            track_ids = r.boxes.id.cpu().numpy()
            boxes = r.boxes.xyxy.cpu().numpy()
            classes = r.boxes.cls.cpu().numpy()
            
            for track_id, box, cls in zip(track_ids, boxes, classes):
                if int(cls) != TARGET_CLASS:
                    continue
                
                tid = int(track_id)
                current_frame_ids.add(tid)
                all_unique_ids.add(tid)
                
                x1, y1, x2, y2 = box
                x_center, y_center = (x1+x2)/2, (y1+y2)/2
                position = (x_center, y_center)
                box_area = (x2 - x1) * (y2 - y1)
                
                cow = cow_database[tid]
                
                # Verificar duplicado
                if is_potential_duplicate(tid, frame_count, position, cow_database):
                    finalized_ids.add(tid)
                    cow_database[tid] = {
                        'first_seen': frame_count, 'last_seen': frame_count, 'count': 1,
                        'positions': [position], 'active': True, 'continuous_start': frame_count,
                        'continuous_frames': 1, 'is_confirmed': False, 'frames_disappeared': 0,
                        'gps_location': None, 'in_revisited_area': False, 'bbox_center': (x_center, y_center),
                        'capture': None, 'best_box': None, 'best_frame': None, 'best_box_area': 0
                    }
                    continue
                
                cow['frames_disappeared'] = 0
                
                if cow['count'] == 0:
                    cow['first_seen'] = cow['continuous_start'] = frame_count
                    cow['continuous_frames'] = 1
                    cow['bbox_center'] = (x_center, y_center)
                    pending_ids.add(tid)
                else:
                    cow['continuous_frames'] += 1
                    cow['bbox_center'] = (x_center, y_center)
                
                cow['last_seen'] = frame_count
                cow['count'] += 1
                cow['positions'].append(position)
                if len(cow['positions']) > 10:
                    cow['positions'].pop(0)
                
                # Guardar el mejor frame (bbox más grande) para cada vaca
                if box_area > cow['best_box_area']:
                    cow['best_box_area'] = box_area
                    cow['best_box'] = box.copy()
                    cow['best_frame'] = frame_count
                    
                    # Dibujar bbox en el frame para guardar
                    frame_with_box = resized_frame.copy()
                    cv2.rectangle(frame_with_box, (int(x1), int(y1)), (int(x2), int(y2)), (0, 255, 0), 2)
                    cv2.putText(frame_with_box, f"ID:{tid}", (int(x1), int(y1)-5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 2)
                    
                    pending_cow_captures[tid] = {
                        'clean_frame': resized_frame.copy(),
                        'bbox_frame': frame_with_box,
                        'box': box.copy(),
                        'frame_num': frame_count
                    }
                
                # Confirmar vaca
                if not cow['is_confirmed'] and not cow['in_revisited_area'] and cow['continuous_frames'] >= min_continuous_frames:
                    if is_revisiting:
                        cow['in_revisited_area'] = True
                        cow['is_confirmed'] = False
                        revisited_area_count += 1
                        
                        if telem is not None:
                            cow_gps = pixel_to_gps(
                                x_center, y_center, DESIRED_RESOLUTION[0], DESIRED_RESOLUTION[1],
                                telem['latitude'], telem['longitude'], telem['rel_alt'], telem['pitch'], telem['yaw']
                            )
                            cow['gps_location'] = cow_gps
                    else:
                        cow['is_confirmed'] = True
                        confirmed_cows.add(tid)
                        
                        if telem is not None:
                            cow_gps = pixel_to_gps(
                                x_center, y_center, DESIRED_RESOLUTION[0], DESIRED_RESOLUTION[1],
                                telem['latitude'], telem['longitude'], telem['rel_alt'], telem['pitch'], telem['yaw']
                            )
                            cow['gps_location'] = cow_gps
                    
                    if tid in pending_ids:
                        pending_ids.remove(tid)
                
                if cow['is_confirmed']:
                    current_confirmed_ids.add(tid)
                    current_boxes.append({
                        'tid': tid, 'box': box, 'area': box_area, 'center': (x_center, y_center)
                    })
                
                # Dibujar en bbox_frame para visualización
                if cow['in_revisited_area']:
                    color = (0, 0, 255)
                    label = f"ID:{tid} [REV]"
                elif cow['is_confirmed']:
                    color = (0, 255, 0)
                    label = f"ID:{tid}"
                else:
                    color = (0, 165, 255)
                    label = f"ID:{tid} ({cow['continuous_frames']}/{min_continuous_frames})"
                
                cv2.rectangle(bbox_frame, (int(x1), int(y1)), (int(x2), int(y2)), color, 2)
                cv2.putText(bbox_frame, label, (int(x1), int(y1)-5), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)
        
        # Actualizar desaparecidas
        for tid in list(cow_database.keys()):
            if tid not in current_frame_ids and cow_database[tid]['active']:
                cow_database[tid]['frames_disappeared'] += 1
                if cow_database[tid]['frames_disappeared'] > MAX_DISAPPEAR_FRAMES:
                    if not cow_database[tid]['is_confirmed']:
                        cow_database[tid]['continuous_frames'] = 0
                        if tid in pending_ids:
                            pending_ids.remove(tid)
        
        # Actualizar máximo simultáneo
        n_confirmed = len(current_confirmed_ids)
        if n_confirmed > max_confirmed_simultaneous:
            max_confirmed_simultaneous = n_confirmed
        
        # Capturas especiales
        if n_confirmed > captures_metadata['max_cows']['count']:
            captures_metadata['max_cows'] = {
                'count': n_confirmed,
                'files': save_dual_capture(resized_frame, bbox_frame, 'max_cows', frame_count, output_dir),
                'frame': frame_count,
                'telemetry': telem
            }
        
        if n_confirmed > 0 and captures_metadata['first_cow']['frame'] == -1:
            captures_metadata['first_cow'] = {
                'files': save_dual_capture(resized_frame, bbox_frame, 'first_cow', frame_count, output_dir),
                'frame': frame_count,
                'telemetry': telem
            }
        
        # Closest/Furthest/Grouped/Lone
        if len(current_boxes) > 0:
            largest_box = max(current_boxes, key=lambda x: x['area'])
            if largest_box['area'] > captures_metadata['closest_cow'].get('area', 0):
                captures_metadata['closest_cow'] = {
                    'area': largest_box['area'],
                    'files': save_dual_capture(resized_frame, bbox_frame, 'closest_cow', frame_count, output_dir),
                    'frame': frame_count,
                    'telemetry': telem
                }
            
            smallest_box = min(current_boxes, key=lambda x: x['area'])
            if captures_metadata['furthest_cow']['area'] == 0 or smallest_box['area'] < captures_metadata['furthest_cow']['area']:
                captures_metadata['furthest_cow'] = {
                    'area': smallest_box['area'],
                    'files': save_dual_capture(resized_frame, bbox_frame, 'furthest_cow', frame_count, output_dir),
                    'frame': frame_count,
                    'telemetry': telem
                }
            
            if len(current_boxes) >= 2:
                centers = [b['center'] for b in current_boxes]
                avg_dist = np.mean([calculate_distance(centers[i], centers[j]) 
                                   for i in range(len(centers)) for j in range(i+1, len(centers))])
                
                if avg_dist < captures_metadata['most_grouped']['avg_dist']:
                    captures_metadata['most_grouped'] = {
                        'avg_dist': avg_dist,
                        'files': save_dual_capture(resized_frame, bbox_frame, 'most_grouped', frame_count, output_dir),
                        'frame': frame_count,
                        'telemetry': telem
                    }
                
                if avg_dist > captures_metadata['lone_cow']['avg_dist']:
                    captures_metadata['lone_cow'] = {
                        'avg_dist': avg_dist,
                        'files': save_dual_capture(resized_frame, bbox_frame, 'lone_cow', frame_count, output_dir),
                        'frame': frame_count,
                        'telemetry': telem
                    }
        
        # Captura periódica
        if frame_count % CAPTURE_INTERVAL_FRAMES == 0:
            files = save_dual_capture(resized_frame, bbox_frame, 'periodic', frame_count, output_dir)
            captures_metadata['periodic'].append({'files': files, 'frame': frame_count, 'telemetry': telem})
        
        # Guardar frame en video
        if save_video and video_writer:
            info = f"Confirmadas: {len(confirmed_cows)}"
            if is_revisiting:
                info += " [REVISITA]"
            cv2.putText(bbox_frame, info, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2)
            video_writer.write(bbox_frame)
        
        # Log cada 100 frames procesados
        if processed_count % 100 == 0:
            elapsed = time.time() - start_time
            fps_proc = processed_count / elapsed if elapsed > 0 else 0
            print(f"Frame {frame_count:,}/{total_frames:,} | Confirmadas: {len(confirmed_cows)} | {fps_proc:.1f} fps")
    
    # Cleanup
    cap.release()
    if video_writer:
        video_writer.release()
    cv2.destroyAllWindows()
    
    # Guardar capturas individuales de cada vaca confirmada
    print(f"\n📸 Guardando capturas de {len(confirmed_cows)} vacas...")
    
    for tid in confirmed_cows:
        cow = cow_database[tid]
        if tid in pending_cow_captures:
            capture_data = pending_cow_captures[tid]
            cow['capture'] = save_cow_capture(
                capture_data['clean_frame'],
                capture_data['bbox_frame'],
                tid,
                capture_data['box'],
                capture_data['frame_num'],
                output_dir
            )
            print(f"   ✅ Vaca #{tid} - Frame {capture_data['frame_num']}")
    
    # Resultados finales
    total_time = time.time() - start_time
    
    # Convertir metadata a serializable
    for k, v in captures_metadata.items():
        if isinstance(v, dict):
            for sub_k, sub_v in v.items():
                v[sub_k] = convert_to_serializable(sub_v)
        elif isinstance(v, list):
            for item in v:
                for sub_k, sub_v in item.items():
                    item[sub_k] = convert_to_serializable(sub_v)
    
    # Datos de vacas confirmadas
    confirmed_data = [
        {
            'track_id': int(tid),
            'detections': int(data['count']),
            'duration_s': round(float((data['last_seen'] - data['first_seen']) / fps), 1) if fps else 0,
            'gps_location': data['gps_location'],
            'in_revisited_area': data['in_revisited_area'],
            'capture': data.get('capture')
        }
        for tid, data in cow_database.items() if data['is_confirmed']
    ]
    
    # Flight info
    path_stats = drone_path.get_stats()
    coverage_info = calculate_coverage_hectares(telemetry_data)
    
    if telemetry_data:
        all_lats = [t['latitude'] for t in telemetry_data.values()]
        all_lons = [t['longitude'] for t in telemetry_data.values()]
        all_alts = [t['rel_alt'] for t in telemetry_data.values()]
        
        flight_info = {
            'center_lat': float(np.mean(all_lats)),
            'center_lon': float(np.mean(all_lons)),
            'min_lat': float(min(all_lats)),
            'max_lat': float(max(all_lats)),
            'min_lon': float(min(all_lons)),
            'max_lon': float(max(all_lons)),
            'avg_altitude_m': float(np.mean(all_alts)),
            'min_altitude_m': float(min(all_alts)),
            'max_altitude_m': float(max(all_alts)),
            'total_path_distance_m': path_stats['total_distance_m'],
            'total_path_distance_km': round(path_stats['total_distance_m'] / 1000, 2),
            'path_waypoints': path_stats['waypoints'],
            'coverage_area_m2': coverage_info['area_m2'],
            'coverage_hectares': coverage_info['hectares'],
            'hull_points': coverage_info['hull_points'],
            # NUEVO: Duración real del video
            'video_duration_seconds': round(video_duration_seconds, 1),
            'video_duration_minutes': round(video_duration_minutes, 2)
        }
    else:
        flight_info = {
            'coverage_area_m2': 0,
            'coverage_hectares': 0,
            'total_path_distance_m': 0,
            'total_path_distance_km': 0,
            'video_duration_seconds': round(video_duration_seconds, 1),
            'video_duration_minutes': round(video_duration_minutes, 2)
        }
    
    # Generar mapa
    map_path = None
    if telemetry_data:
        try:
            map_path = os.path.join(output_dir, 'mapa.html')
            generar_mapa_interactivo_con_ruta(telemetry_data, confirmed_data, drone_path, map_path)
        except Exception as e:
            print(f"⚠️ Error generando mapa: {e}")
    
    print(f"\n{'='*60}")
    print(f"✅ PROCESO COMPLETADO")
    print(f"{'='*60}")
    print(f"🐄 Vacas únicas: {len(confirmed_cows)}")
    print(f"📸 Capturas guardadas: {sum(1 for c in confirmed_data if c.get('capture'))}")
    print(f"🚫 Bloqueadas (revisita): {revisited_area_count}")
    print(f"🛤️ Distancia volada: {path_stats['total_distance_m']:.1f}m ({path_stats['total_distance_m']/1000:.2f}km)")
    print(f"📐 Área cubierta: {coverage_info['hectares']:.2f} hectáreas")
    print(f"🎬 Duración video: {video_duration_minutes:.2f} min")
    print(f"⏱️ Tiempo proceso: {total_time/60:.2f} min")
    print(f"{'='*60}\n")
    
    return {
        'totalCows': len(confirmed_cows),
        'revisitedDetectionsBlocked': revisited_area_count,
        'cows': confirmed_data,
        'captures': captures_metadata,
        'mapPath': map_path,
        'summary': {
            'total_confirmed_cows': len(confirmed_cows),
            'total_time_min': round(total_time/60, 2),
            'max_simultaneous': int(max_confirmed_simultaneous),
            'gps_tracking_enabled': len(telemetry_data) > 0,
            'revisited_detections_blocked': revisited_area_count,
            'drone_path_radius_m': DRONE_PATH_RADIUS_METERS,
            'method': 'drone_path_memory',
            'coverage_hectares': coverage_info['hectares'],
            'coverage_area_m2': coverage_info['area_m2'],
            'video_duration_minutes': round(video_duration_minutes, 2)
        },
        'flightInfo': flight_info
    }


__all__ = ['process_video_with_yolo']