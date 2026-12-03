import { LOCATIONS, RESOURCES } from './data';
import { isLocationStillRunning } from './locationDates';
import type { Location, Resource } from '../types';

/**
 * Работающие центры — одно место для всех фильтров и выборов на сайте
 * (владелец 03.12.2026: «убрать все артефакты прошлой структуры и офисов,
 * чтобы не путаться и не путать клиентов»).
 *
 * Закрытые центры (Палиашвили, Абусеридзе — Location.openUntil в прошлом) и
 * Neo School (залы школы, брони Unbox там не ведутся) в выборах больше не
 * показываются. Их данные остаются в utils/data.ts только для истории:
 * прошедшие брони в них по-прежнему подписаны своим центром.
 */
export function activeLocations(today: Date = new Date()): Location[] {
    return LOCATIONS.filter(l => l.id !== 'neo_school' && l.isActive !== false && isLocationStillRunning(l.id, today));
}

/** Фильтр «по филиалам» нужен, только если работающих центров больше одного. */
export function hasSeveralCenters(today: Date = new Date()): boolean {
    return activeLocations(today).length > 1;
}

/** Сдаваемые кабинеты работающих центров (без закреплённых — их нет в RESOURCES). */
export function activeResources(today: Date = new Date()): Resource[] {
    const ids = new Set(activeLocations(today).map(l => l.id));
    return RESOURCES.filter(r => !!r.locationId && ids.has(r.locationId) && r.isActive !== false);
}

/** Подпись для старого значения центра, которого уже нет среди работающих
 *  (окно расписания специалиста, сохранённое в Unbox Uni). Без неё выпадающий
 *  список молча показывал бы «Онлайн», а сохранялся бы закрытый центр. */
export function closedCenterLabel(id: string | null | undefined, today: Date = new Date()): string | null {
    if (!id || id === '__online__') return null;
    if (activeLocations(today).some(l => l.id === id)) return null;
    const loc = LOCATIONS.find(l => l.id === id);
    return `${loc?.name ?? id} — закрыт, выберите другое место`;
}
