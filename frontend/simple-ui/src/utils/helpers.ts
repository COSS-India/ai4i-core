// Utility helper functions for Simple UI
import { getStoredAccessToken } from './tokenStorage';

/**
 * Decode JWT token and extract tenant_id
 * @returns tenant_id from JWT token or null if not found
 */
export const getTenantIdFromToken = (): string | null => {
  if (typeof window === 'undefined') return null;

  try {
    const token = getStoredAccessToken();
    if (!token || token.trim() === '') {
      return null;
    }

    // Decode JWT payload
    const parts = token.split('.');
    if (parts.length !== 3) {
      return null;
    }

    const payload = parts[1];
    const decoded = atob(payload);
    const payloadObj = JSON.parse(decoded);

    // Extract tenant_id from JWT payload (may be string or number)
    const tid = payloadObj.tenant_id;
    return tid != null && tid !== "" ? String(tid) : null;
  } catch (error) {
    console.error('Failed to extract tenant_id from token:', error);
    return null;
  }
};

/**
 * Get word count from text
 * @param text - Input text
 * @returns Number of words
 */
export const getWordCount = (text: string): number => {
  if (!text || typeof text !== 'string') return 0;
  return text.trim().split(/\s+/).filter(word => word.length > 0).length;
};

/**
 * Format duration in seconds to MM:SS or HH:MM:SS format
 * @param seconds - Duration in seconds
 * @returns Formatted duration string
 */
export const formatDuration = (seconds: number): string => {
  if (!seconds || seconds < 0 || Number.isNaN(seconds)) return '00:00';

  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const secs = Math.floor(seconds % 60);

  if (hours > 0) {
    return `${hours.toString().padStart(2, '0')}:${minutes.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
  }

  return `${minutes.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
};

/** Size of ``text`` in UTF-8 bytes, the way the backend measures text limits. */
export const utf8ByteLength = (text: string): number => new TextEncoder().encode(text).length;

/**
 * Format file size in bytes to human readable format
 * @param bytes - File size in bytes
 * @returns Formatted file size string
 */
export const formatFileSize = (bytes: number): string => {
  if (!bytes || bytes < 0) return '0 B';

  const kb = bytes / 1024;
  const mb = kb / 1024;
  const gb = mb / 1024;

  if (gb >= 1) {
    return `${gb.toFixed(2)} GB`;
  } else if (mb >= 1) {
    return `${mb.toFixed(2)} MB`;
  } else if (kb >= 1) {
    return `${kb.toFixed(2)} KB`;
  }

  return `${bytes} B`;
};

/**
 * Map audio format (e.g. "wav", "mp3") to MIME type for playback.
 * Used so <audio src> and CSP media-src work (blob URLs with correct type).
 */
export const audioFormatToMime = (format: string): string => {
  const f = (format || 'wav').toLowerCase();
  // If the format is already a valid MIME type (like audio/webm), just return it
  if (f.startsWith('audio/')) return f;
  if (f === 'mp3') return 'audio/mpeg';
  return 'audio/wav';
};

/**
 * Create a blob URL from base64-encoded audio. Use this for playback so CSP
 * allows it (media-src allows blob:, not data:). Caller must revoke the URL
 * when done (e.g. when replacing with new audio or on unmount).
 * @param base64 - Base64 encoded audio
 * @param format - Audio format e.g. "wav" or "mp3" (default "wav")
 * @returns Object URL string (blob:...)
 */
export const base64ToAudioObjectUrl = (base64: string, format: string = 'wav'): string => {
  const mime = audioFormatToMime(format);
  const blob = base64ToBlob(base64, mime);
  return URL.createObjectURL(blob);
};

/**
 * Convert base64 string to Blob
 * @param base64 - Base64 encoded string
 * @param mimeType - MIME type of the blob
 * @returns Blob object
 */
export const base64ToBlob = (base64: string, mimeType: string = 'audio/wav'): Blob => {
  try {
    const byteCharacters = atob(base64);
    const byteNumbers = new Array(byteCharacters.length);

    for (let i = 0; i < byteCharacters.length; i++) {
      byteNumbers[i] = byteCharacters.codePointAt(i)!;
    }

    const byteArray = new Uint8Array(byteNumbers);
    return new Blob([byteArray], { type: mimeType });
  } catch (error) {
    console.error('Error converting base64 to blob:', error);
    return new Blob();
  }
};

/**
 * Download file from blob
 * @param blob - Blob object to download
 * @param filename - Name of the file
 */
export const downloadFile = (blob: Blob, filename: string): void => {
  try {
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;

    // Trigger download
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);

    // Cleanup
    URL.revokeObjectURL(url);
  } catch (error) {
    console.error('Error downloading file:', error);
  }
};

/**
 * Truncate text to specified length with ellipsis
 * @param text - Input text
 * @param maxLength - Maximum length
 * @returns Truncated text
 */
export const truncateText = (text: string, maxLength: number): string => {
  if (!text || text.length <= maxLength) return text;
  return text.substring(0, maxLength) + '...';
};

/**
 * Format timestamp to readable date/time string
 * @param timestamp - Unix timestamp in milliseconds
 * @returns Formatted date/time string
 */
export const formatTimestamp = (timestamp: number): string => {
  try {
    return new Date(timestamp).toLocaleString();
  } catch (error) {
    console.error('Error formatting timestamp:', error);
    return 'Invalid Date';
  }
};

/**
 * Add a number of days to an `<input type="date">` value (YYYY-MM-DD).
 * @param dateStr - Date in YYYY-MM-DD format
 * @param days - Number of days to add (may be negative)
 * @returns Resulting date in YYYY-MM-DD format (local time)
 */
export const addDaysToDateInputValue = (dateStr: string, days: number): string => {
  const [y, m, d] = dateStr.split('-').map(Number);
  const date = new Date(y, m - 1, d);
  date.setDate(date.getDate() + days);
  const yy = date.getFullYear();
  const mm = String(date.getMonth() + 1).padStart(2, '0');
  const dd = String(date.getDate()).padStart(2, '0');
  return `${yy}-${mm}-${dd}`;
};

/**
 * Today as an `<input type="date">` value on the UTC day boundary — the same
 * anchor dateInputToStartOfDayIso uses when building a payload, so the bound
 * a picker enforces and the timestamp actually sent can never disagree about
 * which day "today" is. `now` is injectable to keep callers deterministic.
 */
export const todayDateInputValue = (now: Date = new Date()): string =>
  now.toISOString().slice(0, 10);

/**
 * Earliest selectable budget_effective_to: the LATER of one day after
 * budget_effective_from and one day after today.
 *
 * Both bounds are load-bearing and neither implies the other:
 *  - from + 1 keeps the window at least one calendar day long, which is all
 *    auth-service's _validate_effective_to_after_from actually enforces.
 *  - today + 1 stops a To being set in the past. The server permits that, but
 *    is_budget_window_expired then reads the window as already lapsed, and
 *    every API key under the institution starts failing the window gate
 *    immediately. Reachable whenever From is in the past, which is the normal
 *    case when extending a window that opened a while ago — there From is the
 *    stored value and from + 1 alone resolves to a past date.
 *
 * Shared by the Assign Tier modal and the Manage Tier drawer so the two
 * cannot drift apart from each other or from the server.
 */
export const budgetWindowToMinDate = (
  effectiveFrom: string,
  today: string,
): string => {
  const tomorrow = addDaysToDateInputValue(today, 1);
  if (!effectiveFrom) return tomorrow;
  const dayAfterFrom = addDaysToDateInputValue(effectiveFrom, 1);
  // Fixed-width zero-padded YYYY-MM-DD, so lexical order is chronological.
  return dayAfterFrom > tomorrow ? dayAfterFrom : tomorrow;
};

/**
 * Convert an `<input type="date">` value (YYYY-MM-DD) to an ISO timestamp
 * anchored at UTC midnight, matching the backend's UTC-day "not in the past"
 * check (local midnight would shift the day boundary in any UTC+ timezone).
 */
export const dateInputToStartOfDayIso = (dateStr: string): string => {
  const [y, m, d] = dateStr.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d, 0, 0, 0, 0)).toISOString();
};

/**
 * Inverse of dateInputToStartOfDayIso: an ISO timestamp back to the UTC
 * calendar day as an `<input type="date">` value. UTC, not local, so a
 * window stored at 23:59:59.999Z reads back as the same day the backend
 * compares against (see auth-service app/utils/budget_window.as_utc_date).
 * Returns '' for null/undefined/unparseable so it can feed an input directly.
 */
export const isoToDateInputValue = (iso?: string | null): string => {
  if (!iso) return '';
  const parsed = new Date(iso);
  return Number.isNaN(parsed.getTime()) ? '' : parsed.toISOString().slice(0, 10);
};

/**
 * Convert an `<input type="date">` value (YYYY-MM-DD) to an ISO timestamp
 * anchored at UTC end-of-day, matching dateInputToStartOfDayIso's UTC anchor
 * so effective_from/effective_to compare on the same day boundary.
 */
export const dateInputToEndOfDayIso = (dateStr: string): string => {
  const [y, m, d] = dateStr.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d, 23, 59, 59, 999)).toISOString();
};

/**
 * Validate email format
 * @param email - Email string to validate
 * @returns True if valid email format
 */
export const isValidEmail = (email: string): boolean => {
  const emailRegex = /^[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+$/;
  return emailRegex.test(email);
};

/**
 * Generate random string of specified length
 * @param length - Length of the string
 * @returns Random string
 */
export const generateRandomString = (length: number = 8): string => {
  const chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
  const bytes = new Uint8Array(length);
  window.crypto.getRandomValues(bytes);
  return Array.from(bytes).map(b => chars[b % chars.length]).join('');
};

/**
 * Debounce function to limit function calls
 * @param func - Function to debounce
 * @param wait - Wait time in milliseconds
 * @returns Debounced function
 */
export const debounce = <T extends (...args: any[]) => any>(
  func: T,
  wait: number
): ((...args: Parameters<T>) => void) => {
  let timeout: NodeJS.Timeout;
  return (...args: Parameters<T>) => {
    clearTimeout(timeout);
    timeout = setTimeout(() => func(...args), wait);
  };
};

/**
 * Throttle function to limit function calls
 * @param func - Function to throttle
 * @param limit - Time limit in milliseconds
 * @returns Throttled function
 */
export const throttle = <T extends (...args: any[]) => any>(
  func: T,
  limit: number
): ((...args: Parameters<T>) => void) => {
  let inThrottle: boolean;
  return (...args: Parameters<T>) => {
    if (!inThrottle) {
      func(...args);
      inThrottle = true;
      setTimeout(() => (inThrottle = false), limit);
    }
  };
};

/**
 * Convert WebM audio blob to WAV format
 * @param webmBlob - WebM audio blob
 * @param targetSampleRate - Target sample rate (default: 16000)
 * @returns Promise that resolves to WAV blob
 */
export const convertWebmToWav = async (webmBlob: Blob, targetSampleRate: number = 16000): Promise<Blob> => {
  try {
    // Create audio context
    const audioContext = new (window.AudioContext || (window as any).webkitAudioContext)();

    // Decode WebM audio
    const arrayBuffer = await webmBlob.arrayBuffer();
    let audioBuffer: AudioBuffer;

    try {
      audioBuffer = await audioContext.decodeAudioData(arrayBuffer);
    } catch (decodeError) {
      // If decodeAudioData fails, throw error instead of silently returning WebM
      audioContext.close();
      throw new Error(`Failed to decode WebM audio: ${decodeError}`);
    }

    // Get audio data
    let sampleRate = audioBuffer.sampleRate;
    const numChannels = audioBuffer.numberOfChannels;
    const length = audioBuffer.length;

    // Convert multi-channel to mono if needed, or use first channel
    let samples = numChannels > 1 ? new Float32Array(length) : audioBuffer.getChannelData(0);

    if (numChannels > 1) {
      // Mix down to mono
      const channels: Float32Array[] = [];
      for (let i = 0; i < numChannels; i++) {
        channels.push(audioBuffer.getChannelData(i));
      }
      for (let i = 0; i < length; i++) {
        let sum = 0;
        for (let ch = 0; ch < numChannels; ch++) {
          sum += channels[ch][i];
        }
        samples[i] = sum / numChannels;
      }
    }

    // Resample to target sample rate if needed
    if (sampleRate !== targetSampleRate) {
      const resampleRatio = targetSampleRate / sampleRate;
      const newLength = Math.floor(samples.length * resampleRatio);
      const resampledSamples = new Float32Array(newLength);

      // Simple linear interpolation resampling
      for (let i = 0; i < newLength; i++) {
        const srcIndex = i / resampleRatio;
        const srcIndexFloor = Math.floor(srcIndex);
        const srcIndexCeil = Math.min(srcIndexFloor + 1, samples.length - 1);
        const t = srcIndex - srcIndexFloor;
        resampledSamples[i] = samples[srcIndexFloor] * (1 - t) + samples[srcIndexCeil] * t;
      }

      samples = resampledSamples;
      sampleRate = targetSampleRate;
    }

    // Convert float32 samples to int16 PCM
    const pcmData = new Int16Array(samples.length);
    for (let i = 0; i < samples.length; i++) {
      const s = Math.max(-1, Math.min(1, samples[i]));
      pcmData[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
    }

    // Create WAV file header
    const wavHeader = new ArrayBuffer(44);
    const view = new DataView(wavHeader);

    // RIFF header
    const writeString = (offset: number, string: string) => {
      for (let i = 0; i < string.length; i++) {
        view.setUint8(offset + i, string.codePointAt(i)!);
      }
    };

    writeString(0, 'RIFF');
    view.setUint32(4, 36 + pcmData.length * 2, true); // File size - 8
    writeString(8, 'WAVE');
    writeString(12, 'fmt ');
    view.setUint32(16, 16, true); // fmt chunk size
    view.setUint16(20, 1, true); // Audio format (1 = PCM)
    view.setUint16(22, 1, true); // Number of channels (mono)
    view.setUint32(24, sampleRate, true); // Sample rate
    view.setUint32(28, sampleRate * 2, true); // Byte rate
    view.setUint16(32, 2, true); // Block align
    view.setUint16(34, 16, true); // Bits per sample
    writeString(36, 'data');
    view.setUint32(40, pcmData.length * 2, true); // Data chunk size

    // Combine header and PCM data
    const wavData = new Uint8Array(wavHeader.byteLength + pcmData.length * 2);
    wavData.set(new Uint8Array(wavHeader), 0);

    // Convert Int16Array to bytes (little-endian)
    const pcmBytes = new Uint8Array(pcmData.buffer);
    wavData.set(pcmBytes, wavHeader.byteLength);

    // Create WAV blob
    const wavBlob = new Blob([wavData], { type: 'audio/wav' });

    // Cleanup
    audioContext.close();

    return wavBlob;
  } catch (error) {
    console.error('Error converting WebM to WAV:', error);
    // Don't silently fallback - throw error so caller knows conversion failed
    throw error;
  }
};

/**
 * Convert WebM audio blob to MP3 format (deprecated - use convertWebmToWav instead)
 * @param webmBlob - WebM audio blob
 * @returns Promise that resolves to MP3 blob
 * @deprecated Use convertWebmToWav instead for better performance
 */
export const convertWebmToMp3 = async (webmBlob: Blob): Promise<Blob> => {
  try {
    // Create audio context
    const audioContext = new (window.AudioContext || (window as any).webkitAudioContext)();

    // Decode WebM audio
    const arrayBuffer = await webmBlob.arrayBuffer();
    let audioBuffer: AudioBuffer;

    try {
      audioBuffer = await audioContext.decodeAudioData(arrayBuffer);
    } catch (decodeError) {
      // If decodeAudioData fails (e.g., in Firefox), return original WebM blob
      // decodeAudioData may not support WebM in all browsers
      console.warn('decodeAudioData failed, returning original WebM blob:', decodeError);
      audioContext.close();
      return webmBlob;
    }

    // Get audio data
    const sampleRate = audioBuffer.sampleRate;
    const numChannels = audioBuffer.numberOfChannels;
    const length = audioBuffer.length;

    // Convert multi-channel to mono if needed, or use first channel
    const samples = numChannels > 1 ? new Float32Array(length) : audioBuffer.getChannelData(0);

    if (numChannels > 1) {
      // Mix down to mono
      const channels: Float32Array[] = [];
      for (let i = 0; i < numChannels; i++) {
        channels.push(audioBuffer.getChannelData(i));
      }
      for (let i = 0; i < length; i++) {
        let sum = 0;
        for (let ch = 0; ch < numChannels; ch++) {
          sum += channels[ch][i];
        }
        samples[i] = sum / numChannels;
      }
    }

    // Convert float32 samples to int16 PCM
    const pcmData = new Int16Array(samples.length);
    for (let i = 0; i < samples.length; i++) {
      const s = Math.max(-1, Math.min(1, samples[i]));
      pcmData[i] = s < 0 ? s * 0x8000 : s * 0x7FFF;
    }

    // Use lamejs for MP3 encoding (loaded from CDN)
    // Dynamically load lamejs if not available
    if (!(window as any).lamejs) {
      await new Promise<void>((resolve, reject) => {
        const script = document.createElement('script');
        script.src = 'https://cdn.jsdelivr.net/npm/lamejs@1.2.1/lame.min.js';
        script.onload = () => resolve();
        script.onerror = () => reject(new Error('Failed to load lamejs'));
        document.head.appendChild(script);
      });
    }

    const lamejs = (window as any).lamejs;
    const mp3encoder = new lamejs.Mp3Encoder(1, sampleRate, 128); // Always mono

    // Encode PCM to MP3
    const sampleBlockSize = 1152;
    const mp3Data: Uint8Array[] = [];

    for (let i = 0; i < pcmData.length; i += sampleBlockSize) {
      const sampleChunk = pcmData.subarray(i, i + sampleBlockSize);
      const mp3buf = mp3encoder.encodeBuffer(sampleChunk);
      if (mp3buf && mp3buf.length > 0) {
        // Convert to Uint8Array if it's not already
        const buf = mp3buf instanceof Uint8Array ? mp3buf : new Uint8Array(mp3buf);
        mp3Data.push(buf);
      }
    }

    // Flush remaining data
    const mp3buf = mp3encoder.flush();
    if (mp3buf && mp3buf.length > 0) {
      // Convert to Uint8Array if it's not already
      const buf = mp3buf instanceof Uint8Array ? mp3buf : new Uint8Array(mp3buf);
      mp3Data.push(buf);
    }

    // Combine all MP3 chunks into a single Uint8Array
    const totalLength = mp3Data.reduce((sum, arr) => sum + arr.length, 0);
    const combinedMp3Data = new Uint8Array(totalLength);
    let offset = 0;
    for (const chunk of mp3Data) {
      combinedMp3Data.set(chunk, offset);
      offset += chunk.length;
    }

    // Create MP3 blob
    const mp3Blob = new Blob([combinedMp3Data], { type: 'audio/mpeg' });

    // Cleanup
    audioContext.close();

    return mp3Blob;
  } catch (error) {
    console.error('Error converting WebM to MP3:', error);
    // Fallback: return original WebM blob if conversion fails
    console.warn('Falling back to original WebM format');
    return webmBlob;
  }
};
