// src/app/api/processing/monitor-stuck/route.ts
// Monitor de jobs que se quedan "stuck" en starting o processing
// Ejecutar cada 5 minutos via cron

import { NextRequest, NextResponse } from 'next/server';
import { db } from '@/lib/firebase';
import { collection, query, where, getDocs, doc, updateDoc, serverTimestamp, arrayUnion } from 'firebase/firestore';
import { retryFailedJob, destroyVastInstance } from '@/lib/gpu-queue';

const VAST_API_KEY = process.env.VAST_API_KEY;

// Tiempo máximo que una instancia puede estar en "starting" (minutos)
const MAX_STARTING_TIME_MINUTES = 10;

// Tiempo máximo sin actualización en "processing" (minutos)
const MAX_PROCESSING_STALE_MINUTES = 45;

interface VastInstance {
    id: number;
    actual_status: string;
    status_msg: string;
    cur_state: string;
    host_id: number;
    gpu_name: string;
    env?: Record<string, string>;
}

export async function GET(request: NextRequest) {
    const startTime = Date.now();

    console.log('\n' + '='.repeat(60));
    console.log('🔍 MONITOR DE JOBS STUCK');
    console.log('='.repeat(60));
    console.log(`Timestamp: ${new Date().toISOString()}`);

    const results = {
        checked: 0,
        stuck_starting: 0,
        stuck_processing: 0,
        retried: 0,
        failed: 0,
        actions: [] as any[]
    };

    try {
        // 1. OBTENER JOBS EN ESTADO "STARTING" O "PROCESSING"
        const jobsRef = collection(db, 'processing_jobs');

        // Jobs en starting
        const startingQuery = query(jobsRef, where('status', '==', 'starting'));
        const startingSnap = await getDocs(startingQuery);

        // Jobs en processing
        const processingQuery = query(jobsRef, where('status', '==', 'processing'));
        const processingSnap = await getDocs(processingQuery);

        const allJobs = [...startingSnap.docs, ...processingSnap.docs];
        results.checked = allJobs.length;

        console.log(`\n📋 Jobs activos: ${allJobs.length}`);
        console.log(`   - Starting: ${startingSnap.size}`);
        console.log(`   - Processing: ${processingSnap.size}`);

        if (allJobs.length === 0) {
            console.log('✅ No hay jobs activos');
            return NextResponse.json({
                success: true,
                message: 'No active jobs',
                ...results,
                duration: Date.now() - startTime
            });
        }

        // 2. OBTENER ESTADO REAL DE INSTANCIAS EN VAST.AI
        let vastInstances: VastInstance[] = [];

        if (VAST_API_KEY) {
            try {
                const response = await fetch('https://console.vast.ai/api/v0/instances/', {
                    headers: {
                        'Authorization': `Bearer ${VAST_API_KEY}`,
                        'Accept': 'application/json'
                    }
                });

                if (response.ok) {
                    const data = await response.json();
                    vastInstances = data.instances || [];
                    console.log(`🖥️ Instancias en Vast.ai: ${vastInstances.length}`);
                }
            } catch (e) {
                console.log('⚠️ No se pudo conectar a Vast.ai API');
            }
        }

        // 3. ANALIZAR CADA JOB
        const now = new Date();

        for (const jobDoc of allJobs) {
            const job = jobDoc.data();
            const jobId = jobDoc.id;
            const instanceId = job.workerInstanceId;
            const hostId = job.vastHostId;

            console.log(`\n--- Job: ${jobId} ---`);
            console.log(`   Status: ${job.status}`);
            console.log(`   Instance: ${instanceId || 'N/A'}`);
            console.log(`   Host: ${hostId || 'N/A'}`);
            console.log(`   Retry count: ${job.retryCount || 0}/${job.maxRetries || 5}`);

            // Calcular tiempo en estado actual
            const updatedAt = job.updatedAt?.toDate?.() || new Date(job.updatedAt);
            const minutesInState = (now.getTime() - updatedAt.getTime()) / 1000 / 60;
            console.log(`   Tiempo en estado: ${minutesInState.toFixed(1)} min`);

            // Buscar instancia en Vast.ai
            const vastInstance = vastInstances.find(i =>
                String(i.id) === String(instanceId) ||
                i.env?.JOB_ID === jobId
            );

            if (vastInstance) {
                console.log(`   Vast status: ${vastInstance.actual_status} (${vastInstance.status_msg || vastInstance.cur_state})`);
            } else if (instanceId) {
                console.log(`   ⚠️ Instancia NO encontrada en Vast.ai`);
            }

            // ========================================
            // CASO 1: Job en "starting" demasiado tiempo
            // ========================================
            if (job.status === 'starting' && minutesInState > MAX_STARTING_TIME_MINUTES) {
                results.stuck_starting++;
                console.log(`   🚨 STUCK en starting por ${minutesInState.toFixed(1)} min`);

                let shouldRetry = false;
                let reason = '';

                if (!vastInstance && instanceId) {
                    // Instancia desapareció
                    shouldRetry = true;
                    reason = 'Instancia no encontrada en Vast.ai (probablemente falló)';
                } else if (vastInstance?.actual_status === 'exited') {
                    shouldRetry = true;
                    reason = 'Instancia en estado exited';
                } else if (vastInstance?.actual_status === 'offline') {
                    shouldRetry = true;
                    reason = 'Instancia en estado offline';
                } else if (vastInstance?.actual_status === 'error') {
                    shouldRetry = true;
                    reason = `Instancia en error: ${vastInstance.status_msg || 'desconocido'}`;
                } else if (!vastInstance && !instanceId) {
                    // Nunca se creó la instancia
                    shouldRetry = true;
                    reason = 'Nunca se creó la instancia en Vast.ai';
                } else if (minutesInState > MAX_STARTING_TIME_MINUTES * 2) {
                    // Running pero nunca actualizó - worker muerto
                    shouldRetry = true;
                    reason = 'Worker no responde (timeout excesivo)';
                }

                if (shouldRetry) {
                    await handleStuckJob(jobId, job, instanceId, hostId, reason, results);
                }
            }

            // ========================================
            // CASO 2: Job en "processing" sin actualizar
            // ========================================
            if (job.status === 'processing' && minutesInState > MAX_PROCESSING_STALE_MINUTES) {
                results.stuck_processing++;
                console.log(`   🚨 STUCK en processing por ${minutesInState.toFixed(1)} min sin actualizar`);

                let shouldRetry = false;
                let reason = '';

                if (!vastInstance && instanceId) {
                    shouldRetry = true;
                    reason = 'Instancia desapareció durante el procesamiento';
                } else if (vastInstance?.actual_status !== 'running') {
                    shouldRetry = true;
                    reason = `Instancia no está running: ${vastInstance?.actual_status}`;
                } else {
                    // Instancia running pero no actualiza - probablemente colgada
                    shouldRetry = true;
                    reason = 'Worker colgado (no actualiza estado)';
                }

                if (shouldRetry) {
                    await handleStuckJob(jobId, job, instanceId, hostId, reason, results);
                }
            }
        }

        // Resumen
        const duration = Date.now() - startTime;
        console.log('\n' + '-'.repeat(60));
        console.log(`✅ Monitor completado en ${duration}ms`);
        console.log(`   Jobs revisados: ${results.checked}`);
        console.log(`   Stuck en starting: ${results.stuck_starting}`);
        console.log(`   Stuck en processing: ${results.stuck_processing}`);
        console.log(`   Reintentados: ${results.retried}`);
        console.log(`   Fallidos: ${results.failed}`);
        console.log('='.repeat(60) + '\n');

        return NextResponse.json({
            success: true,
            ...results,
            timestamp: new Date().toISOString(),
            duration
        });

    } catch (error: any) {
        console.error('❌ Error en monitor:', error);
        return NextResponse.json({
            success: false,
            error: error.message,
            ...results,
            duration: Date.now() - startTime
        }, { status: 500 });
    }
}

async function handleStuckJob(
    jobId: string,
    job: any,
    instanceId: string | null,
    hostId: number | null,
    reason: string,
    results: any
) {
    console.log(`   🔄 Acción: ${reason}`);

    const jobRef = doc(db, 'processing_jobs', jobId);

    // Verificar límite de reintentos
    const retryCount = job.retryCount || 0;
    const maxRetries = job.maxRetries || 5;

    if (retryCount >= maxRetries) {
        console.log(`   ❌ Máximo de reintentos alcanzado (${retryCount}/${maxRetries})`);

        // Destruir instancia si existe
        if (instanceId) {
            await destroyVastInstance(instanceId);
        }

        // Marcar como failed
        await updateDoc(jobRef, {
            status: 'failed',
            error: `Máximo de reintentos alcanzado. Último error: ${reason}`,
            errorDetails: `Hosts que fallaron: ${(job.failedGpuHosts || []).join(', ')}`,
            failedAt: serverTimestamp(),
            updatedAt: serverTimestamp()
        });

        results.failed++;
        results.actions.push({
            jobId,
            action: 'marked_failed',
            reason: 'max_retries_exceeded'
        });
        return;
    }

    // Verificar que el video no haya expirado
    if (job.videoExpiresAt) {
        const expiresAt = new Date(job.videoExpiresAt);
        if (new Date() > expiresAt) {
            console.log(`   ❌ URL del video expirada`);

            if (instanceId) {
                await destroyVastInstance(instanceId);
            }

            await updateDoc(jobRef, {
                status: 'failed',
                error: 'URL del video expirada - no se puede reintentar',
                failedAt: serverTimestamp(),
                updatedAt: serverTimestamp()
            });

            results.failed++;
            results.actions.push({
                jobId,
                action: 'marked_failed',
                reason: 'video_expired'
            });
            return;
        }
    }

    // Destruir instancia actual si existe
    if (instanceId) {
        console.log(`   🗑️ Destruyendo instancia ${instanceId}...`);
        await destroyVastInstance(instanceId);
    }

    // Actualizar job para retry
    const updateData: any = {
        status: 'queued',
        lastError: reason,
        retryCount: retryCount + 1,
        workerInstanceId: null,
        updatedAt: serverTimestamp()
    };

    // Añadir host a la lista de fallidos si lo conocemos
    if (hostId) {
        updateData.failedGpuHosts = arrayUnion(hostId);
        console.log(`   🚫 Host ${hostId} añadido a lista de fallidos`);
    }

    await updateDoc(jobRef, updateData);

    // Intentar relanzar inmediatamente
    console.log(`   🚀 Reintentando (${retryCount + 1}/${maxRetries})...`);

    try {
        const result = await retryFailedJob(jobId);

        if (result.success) {
            console.log(`   ✅ Relanzado en ${result.gpuName} (host ${result.hostId})`);
            results.retried++;
            results.actions.push({
                jobId,
                action: 'retried',
                newGpu: result.gpuName,
                newHostId: result.hostId,
                price: result.pricePerHour
            });
        } else {
            console.log(`   ⚠️ No se pudo relanzar: ${result.error}`);
            results.actions.push({
                jobId,
                action: 'retry_failed',
                error: result.error
            });
        }
    } catch (error: any) {
        console.log(`   ❌ Error reintentando: ${error.message}`);
        results.actions.push({
            jobId,
            action: 'error',
            error: error.message
        });
    }
}

/**
 * POST - Forzar check de un job específico
 */
export async function POST(request: NextRequest) {
    try {
        const { jobId } = await request.json();

        if (!jobId) {
            return NextResponse.json({ error: 'jobId requerido' }, { status: 400 });
        }

        console.log(`🔍 Check manual para job: ${jobId}`);

        // Obtener job
        const jobRef = doc(db, 'processing_jobs', jobId);
        const { getDoc } = await import('firebase/firestore');
        const jobSnap = await getDoc(jobRef);

        if (!jobSnap.exists()) {
            return NextResponse.json({ error: 'Job no encontrado' }, { status: 404 });
        }

        const job = jobSnap.data();
        const results = { retried: 0, failed: 0, actions: [] as any[] };

        // Forzar retry si está stuck
        if (job.status === 'starting' || job.status === 'processing') {
            await handleStuckJob(
                jobId,
                job,
                job.workerInstanceId,
                job.vastHostId,
                'Retry manual solicitado',
                results
            );
        } else {
            return NextResponse.json({
                success: false,
                error: `Job no está en estado stuck (status: ${job.status})`
            });
        }

        return NextResponse.json({
            success: true,
            jobId,
            ...results
        });

    } catch (error: any) {
        return NextResponse.json({
            success: false,
            error: error.message
        }, { status: 500 });
    }
}

export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';
export const maxDuration = 120;