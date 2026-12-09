/** The fields of the `autoloader` status object this panel reads. */
export interface SAStatus {
    num_paths: number
    current_path: number
    servo_engaged: boolean
    path_states: string[]
    entry_filament: boolean[]
    toolhead_filament: boolean[]
    extruder_filament: boolean[]
    selector_position: number
    path_materials: string[]
    path_brands: string[]
    path_product_lines: string[]
    path_color_names: string[]
    path_color_hexes: string[]
    path_color_types?: string[]
    path_color_hex2s?: string[]
    path_color_hex3s?: string[]
    path_load_temps: number[]
    path_purge_speeds?: number[]
    path_purge_lengths?: number[]
    purge_length: number
    cal_state: string
    guide_open?: boolean
    // [path, count] from SA_PICK_MATERIAL: open that path's profile editor
    material_pick?: number[]
    path_stash_labels?: string[]
    guide_step?: number
    guide_pages?: SAGuidePage[]
    cal_path: number
    cal_prompt: string
    // Flow watch, per path (autoloader.py FlowWatch.get_status)
    flow_sensitivity?: string[]
    flow_limits?: (number[] | null)[]
    flow_ratio?: (number | null)[]
    flow_gap?: (number | null)[]
    flow_gap_worst?: (number | null)[]
}

/** One page of the calibration guide (sa_calibration.guide_pages). */
export interface SAGuidePage {
    title: string
    hint: string
    status: string
    tone: string
    buttons: { label: string; gcode: string }[]
    grid: { tool: number; value: string; done: boolean; gcode: string }[] | null
    expect: string[]
    warn: string[]
}
