import logging

from django.conf import settings
from django.urls import reverse
from geonode.utils import build_absolute_uri
from geonode.metadata.manager import metadata_manager

from geonode_datacite.handler import datacite_handler
from geonode_datacite.models import DataCite

logger = logging.getLogger(__name__)

DATACITE_TYPE_MAPPING = {
    "txt": "Text",
    "csv": "Text",
    "log": "Text",
    "doc": "Text",
    "docx": "Text",
    "ods": "Text",
    "odt": "Text",
    "sld": "Text",
    "qml": "Text",
    "xls": "Text",
    "xlsx": "Text",
    "xml": "Text",
    "bm": "Image",
    "bmp": "Image",
    "dwg": "Image",
    "dxf": "Image",
    "fif": "Image",
    "gif": "Image",
    "jpg": "Image",
    "jpe": "Image",
    "jpeg": "Image",
    "png": "Image",
    "tif": "Image",
    "tiff": "Image",
    "pbm": "Report",
    "odp": "Report",
    "ppt": "Report",
    "pptx": "Report",
    "pdf": "Report",
    "tar": "PhysicalObject",
    "tgz": "PhysicalObject",
    "rar": "PhysicalObject",
    "gz": "PhysicalObject",
    "7z": "PhysicalObject",
    "zip": "PhysicalObject",
    "aif": "Sound",
    "aifc": "Sound",
    "aiff": "Sound",
    "au": "Sound",
    "mp3": "Sound",
    "mpga": "Audiovisual",
    "wav": "Audiovisual",
    "afl": "Audiovisual",
    "avi": "Audiovisual",
    "avs": "Audiovisual",
    "fli": "Audiovisual",
    "mp2": "Sound",
    "mp4": "Audiovisual",
    "mpg": "Audiovisual",
    "ogg": "Audiovisual",
    "webm": "Audiovisual",
    "3gp": "Audiovisual",
    "flv": "Audiovisual",
    "vdo": "Other",
    "glb": "Other",
    "pcd": "Other",
    "gltf": "Other",
    "ifc": "Other",
    "vector": "Dataset",
    "dataset": "Dataset",
    "vector_time": "Dataset",
    "raster": "Dataset",
    "3dtiles": "Dataset",
}


def get_resource_manager(resource):
    try:
        # GeoNode >= 5.1.0
        from geonode.resource.registry import resource_manager_registry
    except ImportError:
        # GeoNode < 5.1.0
        from geonode.resource.manager import resource_manager
        return resource_manager
    return resource_manager_registry.get_for_instance(resource)


def update_resource_doi(resource, doi):
    return get_resource_manager(resource).update(str(resource.uuid), resource, vals={"doi": doi})


def get_creators(metadata):
    creator_field = getattr(settings, "CREATOR_METADATA_FIELD", None)
    if not creator_field:
        # fallback only when no metadata field is configured
        if getattr(settings, "DATACITE_CREATOR", None):
            return [{"name": settings.DATACITE_CREATOR, "nameType": settings.DATACITE_CREATOR_TYPE}]
        return []

    _value = metadata.get(creator_field)
    creators = []
    for item in _value if isinstance(_value, list) else []:
        fullname = (item.get("fullname") or "").strip()
        orcid = item.get("orcid")
        if not fullname and not orcid:
            continue
        creator = {"nameType": "Personal"}
        if fullname:
            name_parts = fullname.rsplit(" ", 1)
            creator["givenName"] = name_parts[0]
            if len(name_parts) == 2:
                creator["familyName"] = name_parts[1]
        if orcid:
            creator["nameIdentifiers"] = [
                {"nameIdentifier": orcid, "schemeUri": "https://orcid.org", "nameIdentifierScheme": "ORCID"}
            ]
        creators.append(creator)
    return creators


def get_doi_payload(resource, event):
    """Data of the resource sent to the DataCite handler to create the DOI"""
    try:
        metadata = metadata_manager.build_schema_instance(resource)
    except Exception as e:
        logger.warning(f"Could not extract metadata using metadata_manager: {e}")
        metadata = {}

    geolocations = []
    if resource.ll_bbox:
        try:
            xmin, xmax, ymin, ymax = (float(coord) for coord in resource.ll_bbox[:4])
            geolocations.append(
                {
                    "geoLocationPoint": {"pointLongitude": (xmin + xmax) / 2, "pointLatitude": (ymin + ymax) / 2},
                    "geoLocationBox": {
                        "westBoundLongitude": xmin,
                        "eastBoundLongitude": xmax,
                        "southBoundLatitude": ymin,
                        "northBoundLatitude": ymax,
                    },
                }
            )
        except Exception as e:
            logger.warning(f"Error extracting geolocation: {e}")

    publisher = {"name": settings.DATACITE_PUBLISHER}
    if publisher_ror_id := getattr(settings, "DATACITE_PUBLISHER_ROR_ID", None):
        publisher["publisherIdentifier"] = publisher_ror_id

    try:
        _link = resource.link_set.filter(link_type="data").last()
        formats = [_link.mime] if _link and _link.mime else []
    except Exception:
        formats = []

    sizes = []
    if file_size_field := getattr(settings, "FILE_SIZE_METADATA_FIELD", None):
        if file_size := metadata.get(file_size_field):
            sizes.append(str(file_size))

    return {
        "event": event,
        "title": resource.title,
        "language": resource.language,
        "resource_type": settings.DATACITE_RESOURCE_TYPE_GENERAL,
        "url": build_absolute_uri(reverse("resolve_uuid", args=[resource.uuid])),
        "abstract": resource.abstract,
        "uuid": resource.uuid,
        "license_name": str(resource.license) if resource.license else "",
        "geolocations": geolocations,
        "creators": get_creators(metadata),
        "publisher": publisher,
        "descriptions": [{"description": resource.abstract, "descriptionType": "Abstract"}] if resource.abstract else [],
        "sizes": sizes,
        "format": formats,
        "version": metadata.get(getattr(settings, "DATACITE_VERSION", None)),
    }


class DataCiteStateError(Exception):
    pass


def generate_doi(resource, event=DataCite.State.draft):
    """
    Create the DOI on DataCite and store it in GeoNode, or publish the existing draft DOI
    when event is findable. Return the DataCite entry
    """
    resource = resource.get_real_instance()
    _obj = DataCite.objects.filter(resource=resource).first()

    if _obj and resource.doi:
        if _obj.state == DataCite.State.draft and event == DataCite.State.findable:
            datacite_handler.publish_doi(pk=resource.doi)
            _obj.state = DataCite.State.findable
            _obj.save()
            return _obj
        raise DataCiteStateError(
            f"DOI for resource '{resource.title}' is already in state '{_obj.state}' and cannot be re-published as '{event}'."
        )

    _response = datacite_handler.create_doi(data=get_doi_payload(resource, event))
    _doi = _response.json()["data"]["id"]

    _obj = _obj or DataCite(resource=resource)
    _obj.url = f"{settings.DATACITE_DETAIL_URL}/{_doi}"
    _obj.state = event
    _obj.save()
    update_resource_doi(resource, _doi)
    return _obj
