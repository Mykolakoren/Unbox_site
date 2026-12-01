/**
 * Ссылка на карту для центра — одна функция на весь сайт (владелец 01.12.2026:
 * «точка на карте из объявления открывается некорректно, не в том месте»).
 *
 * Раньше шесть мест собирали ссылку текстом адреса по-русски («Парнаваз Мепе 99,
 * Батуми»). Google по такому запросу не находит дом, а показывает список
 * посторонних мест: дом «Парнаваз» на Абашидзе, дом 138, гостиницу. Проверено
 * 01.12 в самих картах: точный дом находится только по грузинскому или
 * английскому написанию — а от текста зависеть нельзя вовсе.
 *
 * Поэтому у центра, чьи координаты известны, ссылка ведёт в точку (метка встаёт
 * ровно на дом, на любом языке и в любых картах телефона). У остальных — прежний
 * поиск по адресу: это закрытые центры в истории броней.
 */

/** Точные координаты центров (широта, долгота). Источник — карточка дома в
 *  Google Картах «99 Parnavaz Mepe St, Batumi», сверено 01.12.2026. */
const CENTER_GEO: Readonly<Record<string, readonly [number, number]>> = {
    unbox_99: [41.6458107, 41.6322462],
};

type Place = { id?: string; name?: string; address?: string; lat?: number | null; lng?: number | null };

function geoOf(place: Place): readonly [number, number] | null {
    if (place.id && CENTER_GEO[place.id]) return CENTER_GEO[place.id];
    const lat = Number(place.lat);
    const lng = Number(place.lng);
    // 0,0 и пустые значения — «координат нет», а не точка в океане.
    if (Number.isFinite(lat) && Number.isFinite(lng) && (lat !== 0 || lng !== 0) && place.lat != null && place.lng != null) return [lat, lng];
    return null;
}

/** Открыть центр на карте. null — показывать нечего (нет ни координат, ни адреса). */
export function locationMapUrl(place: Place | undefined | null): string | null {
    if (!place) return null;
    const geo = geoOf(place);
    if (geo) return `https://www.google.com/maps/search/?api=1&query=${geo[0]}%2C${geo[1]}`;
    const text = [place.name, place.address, 'Батуми'].filter(Boolean).join(', ');
    return place.address ? `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(text)}` : null;
}
