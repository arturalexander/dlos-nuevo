'use client';

import { useParams } from 'next/navigation';
import { useState, useEffect, useRef } from 'react';
import { doc, getDoc } from 'firebase/firestore';
import { db } from '@/lib/firebase';
import Link from 'next/link';

interface CowCapture {
    image: string;
    frame: number;
    bbox: number[];
}

interface MissionResults {
    totalCows: number;
    summary: {
        total_confirmed_cows: number;
        total_time_min: number;
        max_simultaneous: number;
        gps_tracking_enabled: boolean;
        coverage_hectares?: number;
        video_duration_minutes?: number;
    };
    flightInfo: {
        center_lat: number;
        center_lon: number;
        avg_altitude_m: number;
        total_path_distance_m?: number;
        total_path_distance_km?: number;
        coverage_hectares?: number;
        video_duration_minutes?: number;
        video_duration_seconds?: number;
    };
    cows: Array<{
        track_id: number;
        detections: number;
        duration_s: number;
        gps_location: [number, number] | null;
        in_revisited_area: boolean;
        capture?: CowCapture;
    }>;
    mapUrl: string;
    allFiles: Record<string, string>;
}

interface MissionData {
    id: string;
    missionName: string;
    siteName: string;
    status: string;
    createdAt: any;
    completedAt?: any;
    processingTimeSeconds?: number;
    results?: MissionResults;
    error?: string;
}

export default function MisionPage() {
    const params = useParams();
    const missionId = params.id as string;

    const [mission, setMission] = useState<MissionData | null>(null);
    const [isLoading, setIsLoading] = useState(true);
    const [error, setError] = useState<string | null>(null);
    const [activeTab, setActiveTab] = useState<'resumen' | 'capturas' | 'datos'>('resumen');

    // Estados para el modal de imágenes
    const [selectedImageIndex, setSelectedImageIndex] = useState<number | null>(null);
    const [scale, setScale] = useState(1);
    const [position, setPosition] = useState({ x: 0, y: 0 });

    // Referencias para gestos táctiles
    const imageRef = useRef<HTMLImageElement>(null);
    const containerRef = useRef<HTMLDivElement>(null);
    const initialDistance = useRef<number>(0);
    const initialScale = useRef<number>(1);
    const lastTouchPosition = useRef<{ x: number; y: number } | null>(null);
    const swipeStartX = useRef<number>(0);
    const swipeStartY = useRef<number>(0);

    useEffect(() => {
        if (missionId) {
            loadMission();
        }
    }, [missionId]);

    const loadMission = async () => {
        if (!missionId) {
            setError('ID de misión no válido');
            setIsLoading(false);
            return;
        }

        try {
            const docRef = doc(db, 'processing_jobs', missionId);
            const docSnap = await getDoc(docRef);

            if (docSnap.exists()) {
                const data = docSnap.data();
                setMission({
                    id: docSnap.id,
                    missionName: data.missionName || 'Sin nombre',
                    siteName: data.siteName || 'Sin sitio',
                    status: data.status,
                    createdAt: data.createdAt,
                    completedAt: data.completedAt,
                    processingTimeSeconds: data.processingTimeSeconds,
                    results: data.results,
                    error: data.error,
                });
            } else {
                setError('Misión no encontrada');
            }
        } catch (err) {
            console.error('Error loading mission:', err);
            setError('Error al cargar la misión');
        } finally {
            setIsLoading(false);
        }
    };

    const formatDate = (timestamp: any) => {
        if (!timestamp) return 'N/A';
        const date = timestamp.toDate ? timestamp.toDate() : new Date(timestamp);
        return date.toLocaleDateString('es-ES', {
            weekday: 'long',
            day: '2-digit',
            month: 'long',
            year: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
        });
    };

    const formatDuration = (seconds?: number) => {
        if (!seconds) return '-';
        if (seconds < 60) return `${seconds.toFixed(0)} seg`;
        return `${(seconds / 60).toFixed(1)} min`;
    };

    const getCowImageUrl = (cow: any) => {
        if (!cow.capture?.image) return null;
        const filename = cow.capture.image;
        if (mission?.results?.allFiles) {
            for (const [k, v] of Object.entries(mission.results.allFiles)) {
                if (k.includes(filename) || k.endsWith(filename)) return v;
            }
        }
        return null;
    };

    // Obtener lista de URLs de imágenes válidas
    const getImageUrls = (): string[] => {
        if (!mission?.results?.cows) return [];
        return mission.results.cows
            .map(getCowImageUrl)
            .filter((url): url is string => url !== null);
    };

    const imageUrls = getImageUrls();
    const currentImageUrl = selectedImageIndex !== null ? imageUrls[selectedImageIndex] : null;

    // Función para obtener distancia entre dos toques
    const getDistance = (touch1: React.Touch, touch2: React.Touch) => {
        const dx = touch1.clientX - touch2.clientX;
        const dy = touch1.clientY - touch2.clientY;
        return Math.sqrt(dx * dx + dy * dy);
    };

    // Handler para inicio de toque
    const handleTouchStart = (e: React.TouchEvent) => {
        if (e.touches.length === 2) {
            // Pellizco para zoom
            e.preventDefault();
            const distance = getDistance(e.touches[0], e.touches[1]);
            initialDistance.current = distance;
            initialScale.current = scale;
            lastTouchPosition.current = null;
        } else if (e.touches.length === 1) {
            // Un solo dedo - para swipe o pan
            const touch = e.touches[0];
            swipeStartX.current = touch.clientX;
            swipeStartY.current = touch.clientY;

            if (scale > 1) {
                // Si hay zoom, preparar para pan
                lastTouchPosition.current = { x: touch.clientX, y: touch.clientY };
            }
        }
    };

    // Handler para movimiento de toque
    const handleTouchMove = (e: React.TouchEvent) => {
        if (e.touches.length === 2) {
            // Zoom con pellizco
            e.preventDefault();
            const distance = getDistance(e.touches[0], e.touches[1]);
            const newScale = Math.min(
                Math.max((distance / initialDistance.current) * initialScale.current, 1),
                4
            );
            setScale(newScale);
        } else if (e.touches.length === 1 && scale > 1 && lastTouchPosition.current) {
            // Pan cuando hay zoom
            e.preventDefault();
            const touch = e.touches[0];
            const deltaX = touch.clientX - lastTouchPosition.current.x;
            const deltaY = touch.clientY - lastTouchPosition.current.y;

            setPosition(prev => ({
                x: prev.x + deltaX,
                y: prev.y + deltaY
            }));

            lastTouchPosition.current = { x: touch.clientX, y: touch.clientY };
        }
    };

    // Handler para fin de toque
    const handleTouchEnd = (e: React.TouchEvent) => {
        if (e.changedTouches.length === 1 && scale === 1) {
            // Detectar swipe solo si no hay zoom
            const touch = e.changedTouches[0];
            const deltaX = touch.clientX - swipeStartX.current;
            const deltaY = Math.abs(touch.clientY - swipeStartY.current);

            // Swipe horizontal con threshold
            if (Math.abs(deltaX) > 50 && deltaY < 100) {
                if (deltaX > 0) {
                    // Swipe derecha - imagen anterior
                    navigateImage('prev');
                } else {
                    // Swipe izquierda - imagen siguiente
                    navigateImage('next');
                }
            }
        }

        lastTouchPosition.current = null;
    };

    // Navegar entre imágenes
    const navigateImage = (direction: 'prev' | 'next') => {
        if (selectedImageIndex === null) return;

        if (direction === 'next' && selectedImageIndex < imageUrls.length - 1) {
            setSelectedImageIndex(selectedImageIndex + 1);
            resetZoom();
        } else if (direction === 'prev' && selectedImageIndex > 0) {
            setSelectedImageIndex(selectedImageIndex - 1);
            resetZoom();
        }
    };

    // Resetear zoom y posición
    const resetZoom = () => {
        setScale(1);
        setPosition({ x: 0, y: 0 });
    };

    // Cerrar modal
    const closeModal = () => {
        setSelectedImageIndex(null);
        resetZoom();
    };

    // Abrir imagen en índice específico
    const openImage = (index: number) => {
        setSelectedImageIndex(index);
        resetZoom();
    };

    if (isLoading) {
        return (
            <div className="flex items-center justify-center min-h-[60vh]">
                <div className="text-center">
                    <span className="text-4xl animate-pulse">🐄</span>
                    <p className="mt-4 text-slate-500">Cargando misión...</p>
                </div>
            </div>
        );
    }

    if (error || !mission) {
        return (
            <div className="flex items-center justify-center min-h-[60vh]">
                <div className="text-center">
                    <span className="text-6xl">❌</span>
                    <h2 className="text-2xl font-bold mt-4">{error || 'Misión no encontrada'}</h2>
                    <p className="text-slate-500 mt-2">ID: {missionId || 'No especificado'}</p>
                    <Link href="/misiones" className="inline-block mt-4 px-6 py-2 bg-primary text-white rounded-lg hover:bg-primary/90">
                        Ver todas las misiones
                    </Link>
                </div>
            </div>
        );
    }

    const results = mission.results;

    // Calcular km recorridos
    const kmRecorridos = results?.flightInfo?.total_path_distance_km ||
        ((results?.flightInfo?.total_path_distance_m || 0) / 1000);

    // Calcular hectáreas
    const hectareas = results?.flightInfo?.coverage_hectares ||
        results?.summary?.coverage_hectares || 0;

    return (
        <>
            {/* Header */}
            <header className="h-auto min-h-16 border-b border-slate-200 flex flex-col md:flex-row md:items-center justify-between px-4 lg:px-8 py-4 bg-white/50 backdrop-blur-md shrink-0 sticky top-0 z-40 gap-4">
                <div>
                    <Link href="/misiones" className="text-sm text-primary hover:underline mb-1 inline-flex items-center gap-1">
                        <span className="material-icons-round text-sm">arrow_back</span>
                        Volver a misiones
                    </Link>
                    <h2 className="text-xl font-bold">{mission.missionName.replace('dlos_', '')}</h2>
                    <p className="text-xs text-slate-500">{mission.siteName} • {formatDate(mission.createdAt)}</p>
                </div>
                <div className="flex items-center gap-3">
                    {mission.status === 'completed' && (
                        <div className="flex items-center gap-2 bg-emerald-100 text-emerald-700 px-4 py-2 rounded-lg">
                            <span className="material-icons-round text-sm">check_circle</span>
                            <span className="font-bold">{results?.totalCows || 0} vacas detectadas</span>
                        </div>
                    )}
                    {mission.status === 'processing' && (
                        <div className="flex items-center gap-2 bg-blue-100 text-blue-700 px-4 py-2 rounded-lg animate-pulse">
                            <span className="material-icons-round text-sm">sync</span>
                            <span className="font-bold">Procesando...</span>
                        </div>
                    )}
                    {mission.status === 'failed' && (
                        <div className="flex items-center gap-2 bg-red-100 text-red-700 px-4 py-2 rounded-lg">
                            <span className="material-icons-round text-sm">error</span>
                            <span className="font-bold">Error</span>
                        </div>
                    )}
                </div>
            </header>

            {/* Tabs */}
            <div className="border-b border-slate-200 bg-white px-4 lg:px-8">
                <div className="flex gap-1 overflow-x-auto hide-scrollbar">
                    {(['resumen', 'capturas', 'datos'] as const).map((tab) => (
                        <button
                            key={tab}
                            onClick={() => setActiveTab(tab)}
                            className={`px-4 py-3 text-sm font-medium border-b-2 transition-all whitespace-nowrap ${activeTab === tab
                                ? 'border-primary text-primary'
                                : 'border-transparent text-slate-500 hover:text-slate-700'
                                }`}
                        >
                            {tab === 'resumen' && '📊 Resumen'}
                            {tab === 'capturas' && `📸 Capturas (${results?.cows?.length || 0})`}
                            {tab === 'datos' && '📋 Datos'}
                        </button>
                    ))}
                </div>
            </div>

            <div className="flex-1 overflow-y-auto p-4 lg:p-8 hide-scrollbar pb-24 lg:pb-8">
                {/* Tab: Resumen */}
                {activeTab === 'resumen' && results && (
                    <div className="space-y-6">
                        {/* KPIs - Lado a lado en móvil */}
                        <div className="grid grid-cols-2 gap-3">
                            <div className="bg-white p-4 md:p-6 rounded-2xl border border-slate-200 shadow-sm">
                                <div className="flex items-center gap-2 mb-2">
                                    <div className="p-2 bg-emerald-100 rounded-lg">
                                        <span className="material-icons-round text-emerald-600 text-lg md:text-2xl">pets</span>
                                    </div>
                                </div>
                                <p className="text-[10px] md:text-xs text-slate-500 uppercase font-bold">Vacas Detectadas</p>
                                <p className="text-2xl md:text-3xl font-bold text-slate-800">{results.totalCows}</p>
                            </div>

                            <div className="bg-white p-4 md:p-6 rounded-2xl border border-slate-200 shadow-sm">
                                <div className="flex items-center gap-2 mb-2">
                                    <div className="p-2 bg-blue-100 rounded-lg">
                                        <span className="material-icons-round text-blue-600 text-lg md:text-2xl">square_foot</span>
                                    </div>
                                </div>
                                <p className="text-[10px] md:text-xs text-slate-500 uppercase font-bold">Hectáreas Inspeccionadas</p>
                                <p className="text-2xl md:text-3xl font-bold text-slate-800">
                                    {hectareas.toFixed(1)}
                                    <span className="text-sm md:text-lg font-normal text-slate-500 ml-1">ha</span>
                                </p>
                            </div>
                        </div>

                        {/* Mapa */}
                        <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden">
                            <div className="p-4 border-b border-slate-100 flex items-center gap-2">
                                <span className="material-icons-round text-primary">map</span>
                                <h3 className="font-bold text-slate-800">Mapa de Detecciones</h3>
                            </div>
                            <div className="h-[400px] md:h-[500px]">
                                {results.mapUrl ? (
                                    <iframe
                                        src={results.mapUrl}
                                        title="Mapa de la misión"
                                        className="w-full h-full"
                                        sandbox="allow-scripts allow-same-origin"
                                        style={{ border: 'none' }}
                                    />
                                ) : (
                                    <div className="flex items-center justify-center h-full text-slate-500">
                                        <div className="text-center">
                                            <span className="material-icons-round text-6xl text-slate-300">map</span>
                                            <p className="mt-4">Mapa no disponible</p>
                                        </div>
                                    </div>
                                )}
                            </div>
                        </div>
                    </div>
                )}

                {/* Tab: Capturas */}
                {activeTab === 'capturas' && results && (
                    <div className="space-y-6">
                        <div className="flex items-center justify-between">
                            <h3 className="font-bold text-slate-800">
                                Vacas Detectadas ({results.cows?.length || 0})
                            </h3>
                            <p className="text-sm text-slate-500">
                                Toca para ampliar
                            </p>
                        </div>

                        {!results.cows || results.cows.length === 0 ? (
                            <div className="bg-white rounded-xl border border-slate-200 p-12 text-center">
                                <span className="material-icons-round text-6xl text-slate-300">photo_library</span>
                                <p className="mt-4 text-slate-500">No hay capturas disponibles</p>
                            </div>
                        ) : (
                            <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-4">
                                {results.cows.map((cow, index) => {
                                    const imageUrl = getCowImageUrl(cow);
                                    if (!imageUrl) return null;

                                    const imageIndex = imageUrls.indexOf(imageUrl);

                                    return (
                                        <div
                                            key={cow.track_id}
                                            className="bg-white rounded-xl border border-slate-200 overflow-hidden hover:shadow-lg hover:border-primary/30 transition-all group"
                                        >
                                            <div
                                                className="relative aspect-video bg-slate-100 cursor-pointer overflow-hidden"
                                                onClick={() => openImage(imageIndex)}
                                            >
                                                <img
                                                    src={imageUrl}
                                                    alt={`Vaca #${cow.track_id}`}
                                                    className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                                                />
                                                <div className="absolute top-2 left-2 bg-emerald-500 text-white px-2 py-1 rounded-full text-xs font-bold shadow">
                                                    #{cow.track_id}
                                                </div>
                                                {cow.gps_location && (
                                                    <div className="absolute top-2 right-2 bg-blue-500 text-white p-1 rounded-full shadow">
                                                        <span className="material-icons-round text-xs">location_on</span>
                                                    </div>
                                                )}
                                            </div>

                                            <div className="p-3">
                                                <div className="flex items-center justify-between mb-2">
                                                    <span className="font-bold text-slate-800">Vaca #{cow.track_id}</span>
                                                    <span className="text-xs text-slate-500">{cow.detections} det.</span>
                                                </div>

                                                {cow.gps_location && (
                                                    <a
                                                        href={`https://www.google.com/maps?q=${cow.gps_location[0]},${cow.gps_location[1]}`}
                                                        target="_blank"
                                                        rel="noopener noreferrer"
                                                        className="flex items-center gap-1 text-xs text-primary hover:underline"
                                                        onClick={(e) => e.stopPropagation()}
                                                    >
                                                        <span className="material-icons-round text-xs">open_in_new</span>
                                                        Ver en mapa
                                                    </a>
                                                )}
                                            </div>
                                        </div>
                                    );
                                })}
                            </div>
                        )}
                    </div>
                )}

                {/* Tab: Datos */}
                {activeTab === 'datos' && results && (
                    <div className="space-y-6">
                        {/* Info de la Misión */}
                        <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden">
                            <div className="p-4 border-b border-slate-100 flex items-center gap-2">
                                <span className="material-icons-round text-primary">info</span>
                                <h3 className="font-bold text-slate-800">Información de la Misión</h3>
                            </div>

                            <div className="divide-y divide-slate-100">
                                <div className="flex items-center justify-between p-4 hover:bg-slate-50">
                                    <div className="flex items-center gap-3">
                                        <div className="p-2 bg-slate-100 rounded-lg">
                                            <span className="material-icons-round text-slate-600">label</span>
                                        </div>
                                        <span className="text-sm text-slate-600">Nombre de la misión</span>
                                    </div>
                                    <span className="font-bold text-slate-800">{mission.missionName.replace('dlos_', '')}</span>
                                </div>

                                <div className="flex items-center justify-between p-4 hover:bg-slate-50">
                                    <div className="flex items-center gap-3">
                                        <div className="p-2 bg-purple-100 rounded-lg">
                                            <span className="material-icons-round text-purple-600">route</span>
                                        </div>
                                        <span className="text-sm text-slate-600">Km recorridos</span>
                                    </div>
                                    <span className="font-bold text-slate-800">{kmRecorridos.toFixed(2)} km</span>
                                </div>

                                <div className="flex items-center justify-between p-4 hover:bg-slate-50">
                                    <div className="flex items-center gap-3">
                                        <div className="p-2 bg-blue-100 rounded-lg">
                                            <span className="material-icons-round text-blue-600">square_foot</span>
                                        </div>
                                        <span className="text-sm text-slate-600">Hectáreas</span>
                                    </div>
                                    <span className="font-bold text-slate-800">{hectareas.toFixed(1)} ha</span>
                                </div>

                                <div className="flex items-center justify-between p-4 hover:bg-slate-50">
                                    <div className="flex items-center gap-3">
                                        <div className="p-2 bg-orange-100 rounded-lg">
                                            <span className="material-icons-round text-orange-600">timer</span>
                                        </div>
                                        <span className="text-sm text-slate-600">Tiempo de procesado</span>
                                    </div>
                                    <span className="font-bold text-slate-800">{formatDuration(mission.processingTimeSeconds)}</span>
                                </div>
                            </div>
                        </div>

                        {/* Download JSON */}
                        <div className="bg-white p-6 rounded-2xl border border-slate-200">
                            <div className="flex items-center justify-between mb-4">
                                <h3 className="font-bold text-slate-800 flex items-center gap-2">
                                    <span className="material-icons-round text-primary">code</span>
                                    Datos JSON
                                </h3>
                                <button
                                    onClick={() => {
                                        const dataStr = JSON.stringify(mission, null, 2);
                                        const blob = new Blob([dataStr], { type: 'application/json' });
                                        const url = URL.createObjectURL(blob);
                                        const a = document.createElement('a');
                                        a.href = url;
                                        a.download = `mission_${mission.id}.json`;
                                        a.click();
                                    }}
                                    className="flex items-center gap-2 bg-primary text-white px-4 py-2 rounded-lg hover:bg-primary/90"
                                >
                                    <span className="material-icons-round text-sm">download</span>
                                    Descargar JSON
                                </button>
                            </div>
                            <details className="group">
                                <summary className="cursor-pointer text-sm text-slate-500 hover:text-primary">
                                    Ver datos completos...
                                </summary>
                                <pre className="mt-4 bg-slate-900 text-emerald-400 p-4 rounded-lg overflow-auto max-h-[300px] text-xs">
                                    {JSON.stringify(mission, null, 2)}
                                </pre>
                            </details>
                        </div>

                        {/* All Files */}
                        {results?.allFiles && Object.keys(results.allFiles).length > 0 && (
                            <div className="bg-white p-6 rounded-2xl border border-slate-200">
                                <h3 className="font-bold text-slate-800 mb-4 flex items-center gap-2">
                                    <span className="material-icons-round text-primary">folder</span>
                                    Archivos ({Object.keys(results.allFiles).length})
                                </h3>
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-2 max-h-[300px] overflow-y-auto">
                                    {Object.entries(results.allFiles).map(([name, url]) => (
                                        <a
                                            key={name}
                                            href={url}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            className="flex items-center gap-3 p-3 bg-slate-50 rounded-lg hover:bg-slate-100 transition-colors"
                                        >
                                            <span className="material-icons-round text-slate-400">
                                                {name.endsWith('.jpg') ? 'image' : name.endsWith('.html') ? 'code' : 'insert_drive_file'}
                                            </span>
                                            <span className="text-sm text-slate-700 flex-1 truncate">{name}</span>
                                            <span className="material-icons-round text-slate-400 text-sm">open_in_new</span>
                                        </a>
                                    ))}
                                </div>
                            </div>
                        )}
                    </div>
                )}

                {/* Status: Processing or Failed */}
                {mission.status !== 'completed' && (
                    <div className="bg-white p-8 rounded-2xl border border-slate-200 text-center">
                        {mission.status === 'processing' || mission.status === 'starting' ? (
                            <>
                                <div className="w-16 h-16 mx-auto mb-4 rounded-full bg-blue-100 flex items-center justify-center animate-pulse">
                                    <span className="material-icons-round text-3xl text-blue-600">sync</span>
                                </div>
                                <h3 className="text-xl font-bold text-slate-800 mb-2">Procesando...</h3>
                                <p className="text-slate-500">
                                    El video está siendo analizado.
                                </p>
                                <button
                                    onClick={loadMission}
                                    className="mt-4 px-4 py-2 bg-slate-100 hover:bg-slate-200 rounded-lg text-sm"
                                >
                                    Actualizar estado
                                </button>
                            </>
                        ) : mission.status === 'failed' ? (
                            <>
                                <div className="w-16 h-16 mx-auto mb-4 rounded-full bg-red-100 flex items-center justify-center">
                                    <span className="material-icons-round text-3xl text-red-600">error</span>
                                </div>
                                <h3 className="text-xl font-bold text-slate-800 mb-2">Error</h3>
                                <p className="text-slate-500 mb-4">{mission.error || 'Error desconocido'}</p>
                            </>
                        ) : (
                            <>
                                <div className="w-16 h-16 mx-auto mb-4 rounded-full bg-yellow-100 flex items-center justify-center">
                                    <span className="material-icons-round text-3xl text-yellow-600">schedule</span>
                                </div>
                                <h3 className="text-xl font-bold text-slate-800 mb-2">En cola</h3>
                                <p className="text-slate-500">Esperando procesamiento.</p>
                            </>
                        )}
                    </div>
                )}
            </div>

            {/* Modal mejorado con navegación y zoom táctil */}
            {selectedImageIndex !== null && currentImageUrl && (
                <div
                    ref={containerRef}
                    className="fixed inset-0 bg-black z-50 flex items-center justify-center"
                    onClick={closeModal}
                    onTouchStart={handleTouchStart}
                    onTouchMove={handleTouchMove}
                    onTouchEnd={handleTouchEnd}
                >
                    {/* Botón cerrar */}
                    <button
                        className="absolute top-4 right-4 text-white text-4xl hover:text-primary z-10 bg-black/50 rounded-full w-12 h-12 flex items-center justify-center"
                        onClick={closeModal}
                    >
                        ×
                    </button>

                    {/* Contador de imágenes */}
                    <div className="absolute top-4 left-4 bg-black/70 text-white px-4 py-2 rounded-full text-sm font-bold z-10">
                        {selectedImageIndex + 1} / {imageUrls.length}
                    </div>

                    {/* Botón anterior */}
                    {selectedImageIndex > 0 && (
                        <button
                            className="absolute left-4 top-1/2 -translate-y-1/2 bg-black/70 text-white p-3 rounded-full hover:bg-black/90 transition-colors z-10"
                            onClick={(e) => {
                                e.stopPropagation();
                                navigateImage('prev');
                            }}
                        >
                            <span className="material-icons-round">chevron_left</span>
                        </button>
                    )}

                    {/* Botón siguiente */}
                    {selectedImageIndex < imageUrls.length - 1 && (
                        <button
                            className="absolute right-4 top-1/2 -translate-y-1/2 bg-black/70 text-white p-3 rounded-full hover:bg-black/90 transition-colors z-10"
                            onClick={(e) => {
                                e.stopPropagation();
                                navigateImage('next');
                            }}
                        >
                            <span className="material-icons-round">chevron_right</span>
                        </button>
                    )}

                    {/* Instrucciones */}
                    <div className="absolute bottom-4 left-1/2 -translate-x-1/2 bg-black/70 text-white/80 px-4 py-2 rounded-full text-xs z-10 flex items-center gap-4">
                        <span>Pellizca para zoom</span>
                        <span>•</span>
                        <span>Desliza para cambiar</span>
                    </div>

                    {/* Imagen */}
                    <img
                        ref={imageRef}
                        src={currentImageUrl}
                        alt={`Captura ${selectedImageIndex + 1}`}
                        className="max-w-full max-h-full object-contain transition-transform duration-200"
                        style={{
                            transform: `scale(${scale}) translate(${position.x / scale}px, ${position.y / scale}px)`,
                            touchAction: 'none',
                        }}
                        onClick={(e) => e.stopPropagation()}
                        draggable={false}
                    />
                </div>
            )}
        </>
    );
}